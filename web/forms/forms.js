/* Caras Lab session forms (design_docs/forms.md).
 *
 * One page: sign in, pick a subject, pick (or add) one of its forms, fill it
 * in for a session, save. Templates are built on the Templates tab. Every
 * entry is first put in an outbox kept in this browser (IndexedDB) and then
 * sent; it leaves the outbox only when the server has confirmed it, so an
 * unreachable server or a lost reply loses nothing. Sending again is safe:
 * the entry's id is minted here, and the database recognises an entry it
 * already has.
 *
 * An entry can carry tags: its template's own, given to every entry, and
 * tags the person chooses from the existing ones. No tag is made while
 * filling in; see the "tags" section.
 *
 * While the server cannot be reached ("offline" below): the page opens from
 * the copy its service worker (forms-sw.js) keeps; it uses what it read
 * while the server could be reached, kept in IndexedDB (the "context"
 * section: subjects, forms with their template version, tags, and the
 * browser's sign-in as the server last stated it); and it lets new entries
 * into the outbox only for the login of that sign-in and only until it ends,
 * as the server stated. Entries from a file made by Download (JSON) can be
 * imported; they are held until their author, signed in, checks and sends
 * them ("import").
 *
 * Values are kept as the text typed and sent as JSON strings, never as JSON
 * numbers: the database stores that text. Everything typed by a person --
 * here or in a template -- is put on the page with textContent, never as
 * HTML. All URLs are relative, so the page works under a proxy prefix.
 */
(function () {
  "use strict";

  // ---------------------------------------------------------------- helpers
  // While nobody is signed in, the views are not in the document but here
  // (takeViewsAway): the code that draws in them finds them all the same.
  const AWAY = document.createDocumentFragment();
  const $ = (id) => document.getElementById(id) || AWAY.getElementById(id);

  function el(tag, attrs, ...children) {
    const e = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === null || v === undefined || v === false) continue;
        if (k === "class") e.className = v;
        else if (k === "text") e.textContent = v;
        else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
        else if (k === "dataset") Object.assign(e.dataset, v);
        else if (v === true) e.setAttribute(k, "");
        else e.setAttribute(k, String(v));
      }
    }
    for (const c of children.flat()) {
      if (c === null || c === undefined || c === false) continue;
      e.appendChild(typeof c === "string" || typeof c === "number" ? document.createTextNode(String(c)) : c);
    }
    return e;
  }

  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); return node; }

  // A project's badge (lab.project_badge), the SVG text the database drew,
  // shown as an image from a data: URL (the CSP's img-src allows data:),
  // never as markup put into the page. Nothing when the project has none.
  function badgeImg(svg, project, size) {
    if (typeof svg !== "string" || !svg) return null;
    return el("img", { class: "pbadge" + (size ? " " + size : ""), alt: "", title: project ? "Project " + project : null,
      src: "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg) });
  }

  // A padlock beside the name of a locked project (LOCK: its project_lock, as
  // api/projects, api/subject and api/context give it), with who locked it,
  // when and why. Nothing when it is not locked, and nothing says so.
  function lockIcon(lock) {
    if (!lock) return null;
    return svgEl("svg", { class: "plock", viewBox: "0 0 16 16", role: "img", "aria-label": lockText(lock) },
      svgEl("title", { text: lockText(lock) }),
      svgEl("path", { d: "M5 7V5a3 3 0 0 1 6 0v2", class: "shackle" }),
      svgEl("rect", { x: 3, y: 7, width: 10, height: 7, rx: 1.5 }));
  }
  function lockText(lock) {
    return `Locked by ${lock.locked_by || lock.locked_login || "an unknown login"}, ${fmtDateTime(lock.locked_at)}${lock.note ? ": " + lock.note : ""}`;
  }

  // ------------------------------------------------- Markdown in a template
  // The texts of a template (an instruction; a heading and a help line, inline
  // only) are read as a small part of Markdown (design_docs/forms.md §3). It
  // is built from elements and text nodes, never from markup: HTML in a text
  // is shown as typed, no image is loaded, and a link is http(s) only.
  // What could be a measurement, a file name or a path is left as typed where
  // Markdown would take characters from it: "> 80%", "a*b", "*.mat", "\\nas\x".
  const MD_MAX_DEPTH = 8;
  const MD_WORD = /[\p{L}\p{N}_]/u;

  function mdLink(url, nodes) {
    let u;
    try { u = new URL(url); } catch (e) { return null; }
    if (!/^https?:\/\//i.test(url) || (u.protocol !== "https:" && u.protocol !== "http:") || u.username || u.password) return null;
    // the title says where a link with a text of its own leads
    return el("a", { href: u.href, title: u.href, target: "_blank", rel: "noopener noreferrer" }, nodes);
  }

  // What stands at I of S as a whole (an escape, code, a link): {len, make},
  // or null. PLAIN: no links (the text of a link).
  function mdAtom(s, i, plain) {
    const c = s[i], rest = () => s.slice(i);
    let m;
    if (c === "\\") {
      const next = s[i + 1] || "", before = s.slice(s.lastIndexOf("\n", i - 1) + 1, i);
      // after a letter or ":" it is a path ("C:\data\*.mat"), unless it ends what one before it began ("\*a\*")
      const path = (at) => at > 0 && /[\p{L}\p{N}_:\\]/u.test(before[at - 1]);
      const began = before.indexOf(c + next);
      const mark = (next && "*_`[~<".includes(next) && (!path(before.length) || (s[i - 1] !== "\\" && began >= 0 && !path(began))))
        || (next && "#>-".includes(next) && !before.trim()) || (next === "." && /^\s*\d+$/.test(before));
      return mark ? { len: 2, make: () => next } : null;
    }
    if (c === "`") {
      const ticks = /^`+/.exec(rest())[0];
      for (let j = i + ticks.length; (j = s.indexOf(ticks, j)) >= 0;) {
        const run = /^`+/.exec(s.slice(j))[0].length;
        if (run === ticks.length) {
          let code = s.slice(i + run, j);
          if (/^ .*\S.* $/s.test(code)) code = code.slice(1, -1);
          return { len: j + run - i, make: () => el("code", { text: code }) };
        }
        j += run;
      }
      return { len: ticks.length, make: () => ticks };
    }
    if (plain) return null;
    if (c === "[" && s[i - 1] !== "!" && (m = /^\[((?:[^[\]\\]|\\[^])+)\]\(((?:[^\s()]|\([^\s()]*\))+)\)/.exec(rest()))) {
      const a = mdLink(m[2], mdInline(m[1], true));
      return { len: m[0].length, make: () => a || m[0] };
    }
    if (c === "<" && (m = /^<(https?:\/\/[^\s<>]+)>/i.exec(rest()))) {
      const a = mdLink(m[1], [m[1]]);
      return { len: m[0].length, make: () => a || m[0] };
    }
    if ((c === "h" || c === "H") && !(i && MD_WORD.test(s[i - 1])) && (m = /^https?:\/\/[^\s<>]+/i.exec(rest()))) {
      // the punctuation after an address is the sentence's
      let url = m[0];
      for (;;) {
        const last = url[url.length - 1];
        if (".,;:!?*_~'\"`]".includes(last) || (last === ")" && url.split(")").length > url.split("(").length)) url = url.slice(0, -1);
        else break;
      }
      const a = mdLink(url, [url]);
      return { len: url.length, make: () => a || url };
    }
    return null;
  }

  // The nodes of the text S: emphasis, code and links.
  function mdInline(s, plain) {
    const out = [], atoms = new Map(), unclosed = new Set(); // (no end after one: none after a later one)
    let text = "";
    const put = (x) => { if (typeof x === "string") text += x; else { if (text) out.push(text); text = ""; out.push(x); } };
    const atom = (i) => { if (!atoms.has(i)) atoms.set(i, mdAtom(s, i, plain)); return atoms.get(i); };
    const runAt = (i) => { let j = i; while (s[j] === s[i]) j++; return j - i; };
    // The end of the emphasis that the K marks before FROM open, or -1.
    const closer = (mark, k, from) => {
      for (let j = from; j < s.length;) {
        const a = atom(j);
        if (a) { j += a.len; continue; }
        if (s[j] !== mark) { j++; continue; }
        const r = runAt(j), after = s.slice(j + r, j + r + 2);
        if (/\S/.test(s[j - 1]) && !/^\.?[\p{L}\p{N}_]/u.test(after) && (r === k || (r === 3 && mark !== "~"))) return j + r - k;
        j += r;
      }
      return -1;
    };
    for (let i = 0; i < s.length;) {
      const a = atom(i);
      if (a) { put(a.make()); i += a.len; continue; }
      if (!"*_~".includes(s[i])) { put(s[i++]); continue; }
      const mark = s[i], k = runAt(i), from = i + k;
      const opens = (mark === "~" ? k === 2 : k <= 3) && !(i && /[\p{L}\p{N}_./\\]/u.test(s[i - 1])) && /[^\s.,;:)]/.test(s[from] || " ");
      const end = opens && !unclosed.has(mark + k) ? closer(mark, k, from) : -1;
      if (opens && end < 0) unclosed.add(mark + k);
      if (end < 0) { put(s.slice(i, from)); i = from; continue; }
      const inner = mdInline(s.slice(from, end), plain);
      put(mark === "~" ? el("s", null, inner) : k === 1 ? el("em", null, inner) : k === 2 ? el("strong", null, inner) : el("strong", null, el("em", null, inner)));
      i = end + k;
    }
    if (text) out.push(text);
    return out;
  }

  const mdIndent = (line) => /^ */.exec(line)[0].length;
  const mdItem = (line) => {
    const m = /^( *)([-*]|(?:0|[1-9]\d{0,8})\.)( +)(\S.*)$/.exec(line);
    return m && { indent: m[1].length, ordered: m[2].length > 1, number: m[2].slice(0, -1), width: m[1].length + m[2].length + m[3].length, text: m[4] };
  };
  const MD_FENCE = /^ {0,3}```[^`]*$/, MD_RULE = /^ {0,3}(?:-{3,}|\*{3,}|_{3,}) *$/, MD_HEAD = /^ {0,3}(#{1,6}) +(\S.*)$/;
  const MD_QUOTE = /^ {0,3}> +(?=[^\s\d.=<>+-]|[>-] )/; // "> 80%" is a comparison

  // The blocks of the LINES of an instruction. A line break is kept as typed.
  function mdBlocks(lines, depth) {
    const out = [];
    const fenceEnd = (i) => { for (let j = i + 1; j < lines.length; j++) if (/^ {0,3}``` *$/.test(lines[j])) return j; return -1; };
    const starts = (i) => depth < MD_MAX_DEPTH && (MD_RULE.test(lines[i]) || MD_HEAD.test(lines[i]) || MD_QUOTE.test(lines[i]) || !!mdItem(lines[i]) || (MD_FENCE.test(lines[i]) && fenceEnd(i) > 0));
    for (let i = 0; i < lines.length;) {
      if (!lines[i].trim()) { i++; continue; }
      if (!starts(i)) {
        const from = i++;
        while (i < lines.length && lines[i].trim() && !starts(i)) i++;
        out.push(el("p", null, mdInline(lines.slice(from, i).join("\n"))));
        continue;
      }
      let m;
      if (MD_FENCE.test(lines[i])) {
        const end = fenceEnd(i);
        out.push(el("pre", null, el("code", { text: lines.slice(i + 1, end).join("\n") })));
        i = end + 1;
      } else if (MD_RULE.test(lines[i])) {
        out.push(el("hr")); i++;
      } else if ((m = MD_HEAD.exec(lines[i]))) {
        // under the section's h3 and the Heading widget's h4
        out.push(el(m[1].length === 1 ? "h5" : "h6", null, mdInline(m[2]))); i++;
      } else if (MD_QUOTE.test(lines[i])) {
        const inner = [];
        while (i < lines.length && (MD_QUOTE.test(lines[i]) || /^ {0,3}> *$/.test(lines[i]))) inner.push(lines[i++].replace(/^ {0,3}> ?/, ""));
        out.push(el("blockquote", null, mdBlocks(inner, depth + 1)));
      } else {
        const ordered = mdItem(lines[i]).ordered, items = [];
        for (;;) {
          let next = i;
          while (next < lines.length && !lines[next].trim()) next++;
          const it = next < lines.length && !MD_RULE.test(lines[next]) ? mdItem(lines[next]) : null;
          if (!it || it.ordered !== ordered) break;
          const inner = [it.text];
          for (i = next + 1; i < lines.length; i++) {
            if (lines[i].trim() && mdIndent(lines[i]) <= it.indent) break;
            inner.push(lines[i].slice(Math.min(mdIndent(lines[i]), it.width)));
          }
          items.push({ number: it.number, nodes: mdBlocks(inner, depth + 1) });
        }
        // The numbers are those typed (a step is never renumbered), except
        // that a list with one number all through ("1." each) is counted.
        const count = items.every((x) => x.number === items[0].number);
        out.push(el(ordered ? "ol" : "ul", null, items.map((x, n) => el("li", { value: ordered ? String(Number(x.number) + (count ? n : 0)) : null }, x.nodes))));
      }
    }
    return out;
  }

  const instructionBox = (text) => el("div", { class: "instruction md span-full" },
    mdBlocks(String(text || "").replace(/\r\n?/g, "\n").split("\n").map((l) => l.replace(/^[ \t]+/, (w) => w.replace(/\t/g, "    "))), 0));
  const headingLine = (text) => el("h4", { class: "fields-heading md span-full" }, mdInline(text || ""));
  const helpLine = (text) => (text ? el("div", { class: "help md" }, mdInline(text)) : null);

  const pad2 = (n) => String(n).padStart(2, "0");
  const ZONE = (() => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch (e) { return ""; } })();

  function parseTs(s) { if (!s) return null; const d = new Date(s); return isNaN(d) ? null : d; }
  function fmtDateTime(s) {
    const d = typeof s === "string" ? parseTs(s) : s;
    if (!d) return s ? String(s) : "—";
    return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  }
  function fmtDate(s) {
    if (!s) return "—";
    if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return s;
    const d = parseTs(s);
    return d ? `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}` : String(s);
  }
  // datetime-local value for a Date, in the browser's zone
  function localInputValue(d) {
    return `${String(d.getFullYear()).padStart(4, "0")}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}T${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  }
  // "2026-11-14T09:30" (local) at the instant AT, one of those a clock here
  // shows it at (localTimeKind) -> "2026-11-14T09:30-05:00"
  function withOffset(localValue, at) {
    const off = -at.getTimezoneOffset();
    const sign = off >= 0 ? "+" : "-";
    const a = Math.abs(off);
    return `${localValue.slice(0, 16)}${sign}${pad2(Math.floor(a / 60))}:${pad2(a % 60)}`;
  }
  // A local date and time (a datetime-local value, read to the minute) in
  // this browser's zone: how often a clock here shows it, and when.
  //   { kind: "once",  at: [Date] }        almost every time
  //   { kind: "twice", at: [Date, Date] }  in the hour repeated when the clocks go back
  //   { kind: "never", at: [] }            in the hour left out when they go forward
  // and null for text that is not a date and time. new Date(text) gives one
  // instant in all three cases and says nothing: of a time that happens
  // twice the first, and for one that never happens another time (an hour
  // later or earlier, by the browser). So the instants are looked for here:
  // the text read as UTC, moved by each offset the zone has within a day of
  // it, and kept where a clock here then shows the text.
  function localTimeKind(localValue) {
    const m = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.exec(localValue || "");
    const asUtc = m ? new Date(m[0] + "Z") : null;
    if (!m || isNaN(asUtc) || asUtc.toISOString().slice(0, 16) !== m[0]) return null;
    const u = asUtc.getTime(), at = [];
    for (const near of [u - 86400000, u, u + 86400000]) {
      const t = u + new Date(near).getTimezoneOffset() * 60000;
      if (localInputValue(new Date(t)) === m[0] && !at.includes(t)) at.push(t);
    }
    at.sort((a, b) => a - b);
    return { kind: ["never", "once", "twice"][Math.min(at.length, 2)], at: at.map((t) => new Date(t)) };
  }
  function uuid() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    const b = crypto.getRandomValues(new Uint8Array(16));
    b[6] = (b[6] & 0x0f) | 0x40; b[8] = (b[8] & 0x3f) | 0x80;
    const h = [...b].map((x) => x.toString(16).padStart(2, "0")).join("");
    return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
  }
  function lsGet(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : v; } catch (e) { return d; } }
  function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* not kept */ } }
  function download(name, type, text) {
    const url = URL.createObjectURL(new Blob([text], { type }));
    const a = el("a", { href: url, download: name });
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
  }
  function debounce(fn, ms) { let t = null; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }

  // The value rules of lab.fn_form_value_problem, checked here first so that
  // a mistake is shown at once; the database checks them again.
  const NUM_RE = /^-?(0|[1-9][0-9]*)(\.[0-9]+)?$/;
  const INT_RE = /^-?(0|[1-9][0-9]*)$/;
  function numberOk(v) { return NUM_RE.test(v) && !/^-0(\.0+)?$/.test(v); }
  function cmpDecimal(a, b) { // exact comparison of two plain decimals
    const sa = a.startsWith("-") ? -1 : 1, sb = b.startsWith("-") ? -1 : 1;
    const ua = a.replace(/^-/, ""), ub = b.replace(/^-/, "");
    const isZero = (u) => /^0(\.0+)?$/.test(u);
    if (isZero(ua) && isZero(ub)) return 0;
    if (sa !== sb) return sa < sb ? -1 : 1;
    const [ia, fa = ""] = ua.split("."), [ib, fb = ""] = ub.split(".");
    let c = ia.length !== ib.length ? (ia.length < ib.length ? -1 : 1) : (ia < ib ? -1 : ia > ib ? 1 : 0);
    if (c === 0) { const n = Math.max(fa.length, fb.length); const x = fa.padEnd(n, "0"), y = fb.padEnd(n, "0"); c = x < y ? -1 : x > y ? 1 : 0; }
    return c * sa;
  }
  // What a spreadsheet opening the CSV would run as a formula (forms.md §5;
  // the rule and the words of lab.fn_formula_problem, which the database
  // applies too): text, a note or a session label that starts with "=",
  // "@", a tab or a carriage return, or with "+" or "-" unless it is a plain
  // number (numberOk, lab.fn_form_number_ok: -3, -0.25). It is refused,
  // never rewritten. Returns why, or null.
  function formulaProblem(v) {
    if (!/^[=@\t\r]/.test(v) && !(/^[+-]/.test(v) && !numberOk(v))) return null;
    const first = v[0] === "\t" ? "a tab" : v[0] === "\r" ? "a carriage return" : `"${v[0]}"`;
    return `starts with ${first}${/^[+-]/.test(v) ? " and is not a plain number" : ""}, which a spreadsheet opening the CSV would run as a formula: start it with another character`;
  }
  // The dates and times the database takes (lab.fn_date_in_range,
  // lab.fn_time_in_range): from 1990 up to, not including, 2200. A date is
  // compared as written, a date and time by its instant, in UTC, so with
  // its offset. V has the right form already. Returns why not, or null.
  const TIME_MIN = Date.UTC(1990, 0, 1), TIME_END = Date.UTC(2200, 0, 1);
  function rangeProblem(v) {
    const day = v.length === 10, t = Date.parse(v);
    if (t >= TIME_MIN && t < TIME_END) return null;
    return `must lie from 1990-01-01 up to, not including, 2200-01-01${day ? "" : ", in UTC"} (got ${v})`;
  }
  function valueProblem(f, v) {
    switch (f.widget) {
      case "number":
      case "integer":
        if (f.widget === "number" && !numberOk(v)) return `"${v}" is not a plain decimal number: write it like 12, -3 or 0.25 (no exponent, leading zeros, "+", spaces or thousands separators)`;
        if (f.widget === "integer" && (!INT_RE.test(v) || v === "-0")) return `"${v}" is not a whole number: write it like 12 or -3`;
        if (f.min != null && cmpDecimal(v, f.min) < 0) return `${v} is below the minimum, ${f.min}`;
        if (f.max != null && cmpDecimal(v, f.max) > 0) return `${v} is above the maximum, ${f.max}`;
        return null;
      case "text":
      case "longtext":
        if (f.widget === "text" && /[\r\n]/.test(v)) return "must be a single line";
        return formulaProblem(v);
      case "choice":
        return (f.options || []).some((o) => o.value === v) ? null : `"${v}" is not one of the choices`;
      case "yesno":
        return v === "yes" || v === "no" ? null : `"${v}" is not yes or no`;
      case "date":
        return /^\d{4}-\d{2}-\d{2}$/.test(v) && !isNaN(new Date(v + "T00:00:00")) ? rangeProblem(v) : `"${v}" is not a date written YYYY-MM-DD`;
      case "time":
        return /^([01]\d|2[0-3]):[0-5]\d(:[0-5]\d)?$/.test(v) ? null : `"${v}" is not a time written HH:MM`;
      case "datetime":
        return /^\d{4}-\d{2}-\d{2}T([01]\d|2[0-3]):[0-5]\d(:[0-5]\d(\.\d{1,6})?)?(Z|[+-]([01]\d|2[0-3]):[0-5]\d)$/.test(v) ? rangeProblem(v) : `"${v}" is not a date and time with its UTC offset`;
      default:
        return null;
    }
  }
  const DATA_WIDGETS = ["number", "integer", "text", "longtext", "choice", "yesno", "date", "time", "datetime"];
  const WIDGET_LABELS = {
    number: "Number", integer: "Whole number", text: "Text (one line)", longtext: "Text (several lines)",
    choice: "Choice", yesno: "Yes / no", date: "Date", time: "Time", datetime: "Date and time",
    heading: "Heading", instruction: "Instruction",
  };
  const INFO_ITEMS = {
    project: "Project", members: "Project members", species: "Species", sex: "Sex", strain: "Strain",
    genotype: "Genotype", date_of_birth: "Date of birth", age: "Age at the session", source: "Source",
    subject_notes: "Subject notes", tags: "Subject tags", latest_weight: "Latest weight (and % of baseline)",
    endpoint: "Endpoint status", last_surgery: "Last surgery", last_entry: "Previous entry on this form",
  };
  const DEFAULT_HEADER = ["project", "species", "sex", "age", "latest_weight", "last_entry"].map((i) => ({ item: i }));

  // ------------------------------------------------------------------ state
  const S = {
    session: null,       // {login, person_name, can_write, csv}
    online: null,
    view: "enter",
    subject: null,       // {subject, subject_forms}
    sfId: null,          // selected subject form
    ctx: null,           // /api/context result for it
    edit: null,          // {mode: 'new'|'correct', entry, formBundle}
    inst: null,          // the entry form on the screen (renderEntry), or null
    entries: [],
    entryColumns: [],    // the fields of the versions they were made on, and those versions (api/entries)
    entryVersions: {},
    entriesMore: false,  // api/entries listed the newest only: there are more
    templates: [],
    builder: null,
    versions: null,      // the versions of one template, while they are shown (openVersions)
    typedWeight: null,   // {subject_id, read()}: the form's body-weight field, while it is open
    shownLogin: null,    // the login whose subject and form the page shows
    subjectAt: null,     // when S.subject was read (ms), and whether it is the kept copy
    subjectKept: false,
    ctxAt: null,         // the same for S.ctx
    ctxKept: false,
    offlineSince: null,  // when the server was found unreachable (ms)
    known: undefined,    // the browser's sign-in as last stated: {login, expires_at, stated_at}, or null
    epoch: 0,            // counts the times everything shown was forgotten (forgetShown)
    statedSeq: 0,        // the request whose statement was applied last (api's counter)
    entriesFor: null,    // the subject form whose entries are listed
  };
  // The service worker (forms-sw.js), and how it served this page.
  const SW = { reg: null, fromCache: null, savedAt: null, controlled: false };

  // ---------------------------------------------------------------- toasts
  let toastTimer = null;
  function toast(msg, kind) {
    const t = $("toast");
    t.textContent = msg; t.className = "toast" + (kind ? " " + kind : ""); t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, kind === "error" ? 9000 : 4500);
  }
  function banner(msg, kind) {
    const b = $("banner");
    if (!msg) { b.hidden = true; return; }
    b.textContent = msg; b.className = "banner" + (kind ? " " + kind : ""); b.hidden = false;
  }

  // ------------------------------------------------------------------- API
  class NetError extends Error {}
  class ApiError extends Error {
    constructor(status, data) { super((data && data.error) || ("The server answered " + status)); this.status = status; this.data = data || {}; }
  }
  function setOnline(on) {
    if (S.online === on) return;
    S.online = on;
    if (S.view === "outbox" && S.session) refreshOutboxCount(); // (some choices there need the server)
    const n = $("net");
    n.textContent = on ? "Server reachable" : "Server unreachable";
    n.className = "net " + (on ? "online" : "offline");
    if (!on) { S.offlineSince = Date.now(); startProbe(); }
    else {
      S.offlineSince = null; stopProbe();
      checkForNewerPage();
      // a page opened offline has its sign-in from the kept statement:
      // the server says now whether it still holds
      if (S.session && S.session.offline) askSession();
    }
    paintOffline();
  }
  // A POST names the login it is made as: AS (an outbox item's author), else
  // the login this page shows. The browser's one cookie may by now be
  // another login's (a sign-in in another tab); the server then does nothing
  // and answers 401 signed_out, so nothing is recorded under a login the
  // page does not show. TIMEOUTMS (optional) gives up on an answer after
  // that long, as if the server could not be reached; it is used only where
  // asking again is harmless (the session, sign-out, and the outbox's sends,
  // which the database recognises by the entry's id).
  async function api(method, path, body, as, timeoutMs) {
    const opts = { method, credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json" } };
    if (method === "POST") {
      opts.headers["Content-Type"] = "application/json";
      opts.headers["X-CarasLab-Forms"] = "1";
      const login = as || (S.session && S.session.login);
      if (login) opts.headers["X-CarasLab-Login"] = encodeURIComponent(login);
      opts.body = JSON.stringify(body || {});
    }
    const ctl = timeoutMs && window.AbortController ? new AbortController() : null;
    let timer = null;
    if (ctl) { opts.signal = ctl.signal; timer = setTimeout(() => ctl.abort(), timeoutMs); }
    const sentAt = Date.now(), seq = ++apiSeq;
    let resp, data = null;
    try {
      try { resp = await fetch(path, opts); } catch (e) { setOnline(false); throw new NetError("unreachable"); }
      try { data = await resp.json(); } catch (e) { data = null; }
    } finally { clearTimeout(timer); }
    if (data === null) { // a proxy's error page: the forms server is not answering
      setOnline(false);
      throw new NetError("no answer");
    }
    noteSession(resp, sentAt, seq);
    setOnline(true);
    if ((resp.status === 401 || resp.status === 503) && data.signed_out) signedOut(data.error);
    if (!resp.ok) throw new ApiError(resp.status, data);
    return data;
  }

  // Every answer of the server states the browser's sign-in as it stands:
  // its login and the seconds left before the server ends it (the earlier
  // of the idle limit and the maximum, server.py SESSION_*_HEADER), or
  // nothing when the browser has none. The last statement is kept (memory,
  // and the context store for the other tabs and for a page opened while
  // the server cannot be reached), timed from when the request was sent, so
  // that it never says more than the server did. The statement of a request
  // sent before the one applied last is ignored (an answer that arrives
  // late, after a sign-out's).
  let apiSeq = 0;
  function noteSession(resp, sentAt, seq) {
    if (seq < S.statedSeq) return;
    const login = resp.headers.get("X-CarasLab-Session-Login"), left = resp.headers.get("X-CarasLab-Session-Expires-In");
    let rec = null;
    if (login !== null && left !== null && /^[0-9]{1,9}$/.test(left)) {
      try { rec = { key: "session", login: decodeURIComponent(login), expires_at: sentAt + Number(left) * 1000, stated_at: sentAt }; } catch (e) { return; }
    }
    S.statedSeq = seq;
    S.known = rec;
    (rec ? cxPut(rec) : cxDelete("session")).catch(() => { /* kept in memory only */ });
  }
  // The latest statement, from whichever tab of this browser had it.
  async function knownSession() {
    try { const rec = await cxGet("session"); return rec || null; } catch (e) { return S.known || null; }
  }
  // Why a new entry (or note change) may not be put in the outbox now, or
  // null. Only while the server is known to be unreachable: then the page
  // lets in entries only for the login of the browser's sign-in, as last
  // stated, and only until that sign-in ends, so that offline use is no
  // wider than a signed-in tab left open. While the server answers, it
  // decides (a request after the sign-in ended is refused, and its entry
  // waits for its author to sign in again).
  async function offlineRefusal() {
    if (S.online !== false || !S.session) return null;
    const rec = await knownSession(), login = S.session.login;
    if (!rec) return `While the server cannot be reached, entries can be made only within a sign-in that is still valid in this browser, and ${login}'s has ended. Keep this page open and sign in again when the server answers; the form keeps what you typed.`;
    if (rec.login !== login) return `While the server cannot be reached, entries can be made only as the login this browser is signed in as, and that is now ${rec.login} (signed in in another tab or window), not ${login}. The form keeps what you typed.`;
    if (Date.now() >= rec.expires_at) return `Your sign-in ended at ${fmtDateTime(new Date(rec.expires_at))}, as the server last stated it. While the server cannot be reached, nothing new can be entered after that: keep this page open and sign in again when the server answers; the form keeps what you typed.`;
    return null;
  }
  class Refused extends Error {}
  const q = (params) => "?" + new URLSearchParams(params).toString();

  // ---------------------------------------------------------------- outbox
  // An entry's item may also have: moved ({form_version}: refused, since the
  // subject's form uses that version by now; its author chooses,
  // versionChoices) and replaces (the ids of the refused entries it goes on
  // from; they are deleted when the database has this one, obIfStill).
  // IndexedDB store "outbox" (keyPath id). Falls back to memory, with a
  // warning, where the browser refuses storage.
  const OB = { db: null, mem: null };
  function obOpen() {
    return new Promise((resolve) => {
      let req;
      try { req = indexedDB.open("caraslab-forms", 1); } catch (e) { resolve(null); return; }
      req.onupgradeneeded = () => { req.result.createObjectStore("outbox", { keyPath: "id" }); };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => resolve(null);
      req.onblocked = () => resolve(null);
    });
  }
  function idbTx(db, name, mode, fn) {
    return new Promise((resolve, reject) => {
      const tx = db.transaction(name, mode);
      const store = tx.objectStore(name);
      let result;
      Promise.resolve(fn(store)).then((r) => { result = r; });
      tx.oncomplete = () => resolve(result);
      tx.onerror = () => reject(tx.error);
      tx.onabort = () => reject(tx.error);
    });
  }
  function obTx(mode, fn) { return idbTx(OB.db, "outbox", mode, fn); }
  async function obAll() {
    if (!OB.db) return [...OB.mem.values()].sort((a, b) => a.seq - b.seq);
    const items = await obTx("readonly", (st) => new Promise((res) => { const r = st.getAll(); r.onsuccess = () => res(r.result); }));
    return items.sort((a, b) => a.seq - b.seq);
  }
  async function obPut(item) { if (!OB.db) { OB.mem.set(item.id, item); return; } await obTx("readwrite", (st) => { st.put(item); }); }
  // Write ITEM back (REMOVE: delete it) only if the outbox still holds it as
  // it was read: not discarded since, nor replaced by an item of the same id
  // with another place or content (one imported after a discard). Read and
  // written in one transaction; true when done. SENT: it is deleted because
  // the database has it; the refused entries it was continued from
  // (item.replaces, continueEntry) go with it, never before.
  function obIfStill(item, remove, sent) {
    const same = (cur) => !!cur && cur.seq === item.seq && contentOf(cur) === contentOf(item);
    const others = (sent && item.replaces) || [];
    const over = (x) => !!x && x.kind === "entry" && (x.state === "attention" || x.state === "held");
    if (!OB.db) {
      if (!same(OB.mem.get(item.id))) return Promise.resolve(false);
      if (remove) OB.mem.delete(item.id); else OB.mem.set(item.id, item);
      for (const id of others) if (over(OB.mem.get(id))) OB.mem.delete(id);
      return Promise.resolve(true);
    }
    return obTx("readwrite", (st) => new Promise((res) => {
      const r = st.get(item.id);
      r.onsuccess = () => {
        if (!same(r.result)) { res(false); return; }
        if (remove) st.delete(item.id); else st.put(item);
        for (const id of others) { const o = st.get(id); o.onsuccess = () => { if (over(o.result)) st.delete(id); }; }
        res(true);
      };
    }));
  }
  async function obInit() {
    OB.db = await obOpen();
    if (!OB.db) {
      OB.mem = new Map();
      $("storage-note").textContent = "This browser does not keep data for this page (private window, or storage blocked). An unsent entry is lost if this page is closed: keep it open until the Unsent tab is empty.";
      $("storage-note").hidden = false;
    } else if (navigator.storage && navigator.storage.persist) {
      try {
        const persisted = await navigator.storage.persist();
        if (!persisted) {
          $("storage-note").textContent = "The browser may clear this page's data under storage pressure or when browsing data is cleared. Unsent entries are kept here until then; download a copy if one is waiting long.";
          $("storage-note").hidden = false;
        }
      } catch (e) { /* not available */ }
    }
  }
  let seqCounter = Date.now() * 1000;
  // Throws Refused, with the reason, when nothing new may go into the
  // outbox now (offlineRefusal): nothing is kept then.
  // REPLACES: the refused entries this one was continued from.
  async function enqueue(kind, payload, summary, replaces) {
    const refusal = await offlineRefusal();
    if (refusal) throw new Refused(refusal);
    const item = {
      id: kind === "entry" ? payload.event_id : `${kind}:${payload.event_id}:${Date.now()}`,
      seq: ++seqCounter, kind, login: S.session.login, created_at: new Date().toISOString(),
      state: "waiting", attempts: 0, last_error: null, problems: null, payload, summary,
    };
    if (replaces && replaces.length) item.replaces = replaces;
    await obPut(item);
    await refreshOutboxCount();
    return item;
  }
  let flushing = false, flushRun = null, flushAgain = false, retryTimer = null, retryDelay = 15000;
  // A send that has had no answer after this long is given up, as when the
  // server cannot be reached (the item stays, and is sent again: the
  // database recognises it by its id), so that it does not hold the outbox
  // lock. Well above what the server allows a request: several statements of
  // up to 30 s each (server.py STATEMENT_TIMEOUT_MS).
  const SEND_TIMEOUT_MS = 180000;
  // Send what is waiting, oldest first. QUIET is the id of an item whose
  // result the caller reports itself; every other result is reported here.
  // An item that the server answers with an error of its own (serverFault)
  // says nothing about the others: it steps aside. It stays in the outbox,
  // with what the server said and when (item.aside), the items after it are
  // sent, and it is tried again, after them, by a send that comes
  // ASIDE_RETRY_MS later or more, or by one a person asks for (EVERYTHING:
  // Send now). Items about the same entry keep their order (sameEntry): a
  // correction, or a note, of an entry that has stepped aside stays behind
  // it. When the server cannot be reached, or says that it is busy (a
  // gateway's 502, 503 or 504, the server's own 503 for a timeout or a
  // deadlock), the send stops: the next item would fare no better.
  const ASIDE_RETRY_MS = 60000;
  const serverFault = (e) => e instanceof ApiError && e.status >= 500 && ![502, 503, 504].includes(e.status);
  // The entries IT is about: the one it makes or changes, and the one it corrects.
  const entriesOf = (it) => [it.payload.event_id, it.payload.supersedes].filter(Boolean);
  const sameEntry = (it, ids) => entriesOf(it).some((id) => ids.has(id));
  const waitingOf = (items, login) => items.filter((i) => i.state === "waiting" && i.login === login);
  // The waiting ITEMS of one login, those that stepped aside and those
  // behind them last; else in the order they were made.
  function sendOrder(items) {
    const ids = new Set(), first = [], last = [];
    for (const it of items) {
      if (it.aside || sameEntry(it, ids)) { entriesOf(it).forEach((id) => ids.add(id)); last.push(it); } else first.push(it);
    }
    return first.concat(last);
  }
  // The earlier item of the same entry that stepped aside and that IT waits for, or null.
  function behindAside(it, items) {
    const before = waitingOf(items, it.login).filter((i) => i.seq < it.seq), ids = new Set(entriesOf(it));
    for (const x of before.reverse()) if (sameEntry(x, ids)) { if (x.aside) return x; entriesOf(x).forEach((id) => ids.add(id)); }
    return null;
  }
  // One send at a time: a call made while one runs sends nothing itself
  // (flushRun is the one running, for a caller that reports what was sent).
  // For an item of the caller's (QUIET) that answer is busy: true, and
  // another send follows the one running, which reports it.
  function flush(quiet, everything) {
    if (flushing && quiet) flushAgain = true;
    if (flushing || !S.session) return Promise.resolve({ sent: 0, waiting: 0, results: {}, busy: flushing });
    flushRun = flushOnce(quiet, everything);
    return flushRun;
  }
  async function flushOnce(quiet, everything) {
    flushing = true;
    const results = {};
    let subjectSent = false; // an entry of the subject shown (not QUIET's): its card's latest weight is read again
    let formSent = false;    // one on the form shown: so is the list of its entries
    const run = async () => {
      let sent = 0, waiting = 0, aside = 0;
      const stuck = new Set(); // the entries of the items that stay
      // (an item "held", imported from a file, is sent only once its author has checked it)
      for (const item of sendOrder(waitingOf(await obAll(), S.session && S.session.login))) {
        if (!S.session || item.login !== S.session.login) continue;
        const resting = item.aside && !everything && Math.abs(Date.now() - Date.parse(item.aside.at)) < ASIDE_RETRY_MS;
        if (resting || sameEntry(item, stuck)) { entriesOf(item).forEach((id) => stuck.add(id)); waiting++; continue; }
        const path = item.kind === "entry" ? "api/entry/submit" : "api/entry/note";
        try {
          const out = await api("POST", path, item.payload, item.login, SEND_TIMEOUT_MS);
          await obIfStill(item, true, true);
          sent++;
          if (item.id !== quiet && item.kind === "entry" && S.subject && item.summary && item.summary.subject_id === S.subject.subject.subject_id) subjectSent = true;
          if (item.id !== quiet && item.kind === "entry" && item.payload.subject_form_id === S.sfId) formSent = true;
          results[item.id] = out;
          if (item.id !== quiet && csvProblem(out.csv)) toast("Saved." + csvProblem(out.csv), "warn");
        } catch (e) {
          if (serverFault(e)) {
            const first = !item.aside;
            item.attempts++; item.last_error = e.message; item.aside = { at: new Date().toISOString(), error: e.message };
            entriesOf(item).forEach((id) => stuck.add(id));
            if (await obIfStill(item, false)) {
              waiting++; aside++;
              if (first && item.id !== quiet) toast(`The server could not store ${itemTitle(item)}: ${sentence(e.message)} It is kept on the Unsent tab and tried again later; the others are sent.`, "error");
            }
            continue;
          }
          if (e instanceof NetError || (e instanceof ApiError && (e.status === 401 || e.status >= 500))) {
            item.state = "waiting"; item.attempts++; item.last_error = e.message;
            // (not written back if it was discarded while it was being sent)
            if (await obIfStill(item, false)) waiting++;
            break; // the server is not there, or busy: the others wait too
          }
          delete item.aside;
          delete item.moved;
          item.state = "attention"; item.attempts++; item.last_error = e.message;
          results[item.id] = { refused: (e.data && e.data.code) || null };
          item.problems = (e.data && e.data.problems) || null;
          // a note changed by someone since the page read it (409): the note
          // as it now is stays with the item, which is kept until its author
          // has seen both and decided (noteConflict)
          if (item.kind === "note" && e.status === 409 && noteNowOk(e.data && e.data.note_now)) item.conflict = e.data.note_now;
          // so with a correction whose entry's note or tags were changed
          // since the page read them (correctionConflict)
          if (item.kind === "entry" && e.status === 409 && e.data && e.data.code === "entry_changed" && entryNowOk({ note: e.data.note_now, tags: e.data.tags_now })) item.conflict = { note: e.data.note_now, tags: e.data.tags_now };
          // the subject's form has moved to another version since the entry was
          // filled in: kept until its author has chosen (versionChoices)
          if (item.kind === "entry" && e.status === 409 && e.data && e.data.code === "form_version_changed" && wholeFrom(e.data.form_version, 1)) item.moved = { form_version: e.data.form_version };
          if (await obIfStill(item, false) && item.kind === "entry" && item.id !== quiet) toast(`Not saved: ${itemTitle(item)}: ${sentence(item.last_error)} It is kept on the Unsent tab.`, "error");
        }
      }
      return { sent, waiting, aside, results };
    };
    try {
      return navigator.locks ? await navigator.locks.request("caraslab-forms-outbox", run) : await run();
    } finally {
      flushing = false;
      await refreshOutboxCount();
      scheduleRetry();
      if (subjectSent) reloadSubject();
      if (formSent) loadHistory();
      if (flushAgain) { flushAgain = false; if (S.online !== false) flush(); }
    }
  }
  async function scheduleRetry() {
    clearTimeout(retryTimer);
    const items = (await obAll()).filter((i) => i.state === "waiting");
    if (!items.length) { retryDelay = 15000; return; }
    retryTimer = setTimeout(() => { flush(); }, retryDelay);
    retryDelay = Math.min(retryDelay * 2, 120000);
  }
  async function refreshOutboxCount() {
    const items = await obAll();
    OB.pendingCount = items.length;
    OB.items = items;
    paintWeight();
    const c = $("outbox-count");
    c.textContent = String(items.length);
    c.classList.toggle("has", items.length > 0);
    if (S.view === "outbox") renderOutbox(items);
    return items;
  }
  // What to add to the report of a change about the subject's CSV file, or
  // "". The server writes the file after it has answered ("queued", nothing
  // to report); "pending" and "conflict" say that it could not write it
  // before this change either.
  function csvProblem(csv) {
    if (csv && csv.status === "pending") return ` The subject's CSV file could not be updated so far (${csv.message}); the server goes on trying.`;
    if (csv && csv.status === "conflict") return ` The subject's CSV file cannot be written: ${csv.message}.`;
    return "";
  }
  // "SUBJ-ID-0123 · Daily check · 2026-11-14 09:30": what an item is about.
  const sentence = (t) => (/[.!?]$/.test(t || "") ? t : (t || "") + "."); // the database's messages end without a period
  const itemTitle = (it) => [it.summary.subject_id, it.summary.form, it.summary.session_label].filter(Boolean).join(" · ");

  // --------------------------------------------------------------- context
  // What the page read while the server could be reached, kept in this
  // browser (IndexedDB "caraslab-forms-context", records {key, ...}) so that
  // it can be used while the server cannot be:
  //   subject:<id>    api/subject (the subject, its forms, baseline, weight)
  //   context:<sf>    api/context (a form: its template version, the top of
  //                   the form, the previous entry)
  //   tags            api/tags (the tags an entry can be given)
  //   session         the browser's sign-in as the server last stated it
  //                   (noteSession): login and until when
  //   profile:<login> how that login is shown (name, person)
  // Each data record has as_of, when it was read. A password is never
  // kept: the page holds one only for the sign-in request. An explicit
  // sign-out deletes every record. Falls back to memory where the browser
  // refuses storage. CX.gen counts the clearings: a read that began before
  // one is not kept after it.
  const CX = { db: null, mem: null, gen: 0 };
  function cxOpen() {
    return new Promise((resolve) => {
      let req;
      try { req = indexedDB.open("caraslab-forms-context", 1); } catch (e) { resolve(null); return; }
      req.onupgradeneeded = () => { req.result.createObjectStore("context", { keyPath: "key" }); };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => resolve(null);
      req.onblocked = () => resolve(null);
    });
  }
  async function cxInit() { CX.db = await cxOpen(); if (!CX.db) CX.mem = new Map(); }
  const cxStore = (mode, fn) => idbTx(CX.db, "context", mode, fn);
  async function cxGet(key) {
    if (!CX.db) return CX.mem ? CX.mem.get(key) : undefined;
    return cxStore("readonly", (st) => new Promise((res) => { const r = st.get(key); r.onsuccess = () => res(r.result); }));
  }
  async function cxPut(rec) { if (!CX.db) { if (CX.mem) CX.mem.set(rec.key, rec); return; } await cxStore("readwrite", (st) => { st.put(rec); }); }
  async function cxDelete(key) { if (!CX.db) { if (CX.mem) CX.mem.delete(key); return; } await cxStore("readwrite", (st) => { st.delete(key); }); }
  async function cxAll() {
    if (!CX.db) return CX.mem ? [...CX.mem.values()] : [];
    return cxStore("readonly", (st) => new Promise((res) => { const r = st.getAll(); r.onsuccess = () => res(r.result); }));
  }
  async function cxClear() {
    CX.gen++;
    if (!CX.db) { if (CX.mem) CX.mem.clear(); return; }
    await cxStore("readwrite", (st) => { st.clear(); });
  }
  // GET PATH from the server and keep the answer under KEY.
  async function fetchAndKeep(path, key) {
    const gen = CX.gen;
    const data = await api("GET", path);
    const at = Date.now();
    if (gen === CX.gen && S.session) cxPut({ key, as_of: at, data }).catch(() => { /* not kept */ });
    return { data, at, kept: false };
  }
  // The server's answer to GET PATH, kept under KEY; the copy kept when the
  // server cannot be reached (at once while it is known not to answer).
  // Returns {data, at, kept}.
  async function readThrough(path, key) {
    if (S.online === false) {
      const rec = await cxGet(key).catch(() => null);
      if (rec) return { data: rec.data, at: rec.as_of, kept: true };
    }
    try { return await fetchAndKeep(path, key); } catch (e) {
      if (!(e instanceof NetError)) throw e;
      const rec = await cxGet(key).catch(() => null);
      if (rec) return { data: rec.data, at: rec.as_of, kept: true };
      throw e;
    }
  }
  // The subjects kept (opened in this browser while the server could be
  // reached) whose id contains TEXT, as api/subjects lists them.
  async function keptSubjects(text) {
    const t = text.toLowerCase();
    const rows = (await cxAll().catch(() => []))
      .filter((r) => r.key.startsWith("subject:") && r.data && r.data.subject)
      .map((r) => ({ subject_id: r.data.subject.subject_id, project: r.data.subject.project, species: r.data.subject.species, sex: r.data.subject.sex, is_endpointed: !!r.data.subject.is_endpointed }))
      .filter((r) => r.subject_id.toLowerCase().includes(t));
    rows.sort((a, b) => (a.is_endpointed - b.is_endpointed) || (a.subject_id < b.subject_id ? -1 : a.subject_id > b.subject_id ? 1 : 0));
    return rows.slice(0, 50);
  }
  function keepProfile(sess) {
    cxPut({ key: "profile:" + sess.login, login: sess.login, person_id: sess.person_id, person_name: sess.person_name, can_write: sess.can_write, csv: sess.csv }).catch(() => { /* not kept */ });
  }

  // ----------------------------------------------------------------- offline
  // While the server cannot be reached: a probe asks for the session every
  // 15 seconds to a minute (and when the browser says the network is back,
  // or the page is shown again); the banner says what the page is using and
  // until when entries can be made.
  const PROBE_TIMEOUT_MS = 8000;
  let probeTimer = null, probeDelay = 15000, asking = false;
  function startProbe() { if (!probeTimer) probeTimer = setTimeout(probe, probeDelay); }
  function stopProbe() { clearTimeout(probeTimer); probeTimer = null; probeDelay = 15000; }
  async function probe() {
    probeTimer = null;
    if (S.online !== false) return;
    if (!(await askSession())) { probeDelay = Math.min(probeDelay * 2, 60000); startProbe(); }
  }
  // Ask the server for the browser's session and act on it; false when it
  // cannot be reached.
  async function askSession() {
    if (asking) return true;
    asking = true;
    let sess;
    try { sess = await api("GET", "api/session", null, null, PROBE_TIMEOUT_MS); } catch (e) { asking = false; return !(e instanceof NetError); }
    asking = false;
    setHelpBase(sess);
    await completeLogout();
    await sessionAnswered(sess);
    return true;
  }
  // The server answered api/session while this page shows S.session.
  async function sessionAnswered(sess) {
    if (!S.session) return;
    if (!sess.signed_in) { signedOut("Your sign-in has ended (the server no longer holds it). Sign in again; entries not yet sent are kept in this browser and are sent while their author is signed in."); return; }
    if (sess.login !== S.session.login) { signedOut(`This browser has signed in as ${sess.login} since this page did (in another tab or window). Sign in again here; entries not yet sent are kept in this browser and are sent while their author is signed in.`); return; }
    const wasOffline = S.session.offline;
    S.session = Object.assign({}, sess, { offline: false });
    keepProfile(sess);
    paintOffline();
    flush();
    // what was read from the kept copy, or not at all, is read again; a form
    // being filled in is never redrawn
    if (wasOffline || S.subjectKept) reloadSubject();
    if (S.sfId && S.entriesFor !== S.sfId) loadHistory();
    if (S.sfId && P.error) loadPlot();
    if (wasOffline) loadTemplatesIfShown();
  }
  // When the server is known to be unreachable, redraw the banner at the
  // end of the sign-in as last stated.
  let expiryTimer = null;
  async function armExpiry() {
    clearTimeout(expiryTimer);
    if (S.online !== false || !S.session) return;
    const rec = await knownSession();
    if (rec && rec.login === S.session.login && rec.expires_at > Date.now()) expiryTimer = setTimeout(paintOffline, Math.min(rec.expires_at - Date.now() + 100, 2147483647));
  }
  // The oldest of the subject and form shown, as read (ms), or null.
  function shownAsOf() {
    const at = [];
    if (S.subject && S.subjectAt) at.push(S.subjectAt);
    if (S.ctx && S.ctxAt && !$("entry-panel").hidden) at.push(S.ctxAt);
    return at.length ? Math.min(...at) : null;
  }
  let paintSeq = 0;
  async function paintOffline() {
    const box = $("offline"), my = ++paintSeq;
    if (S.online !== false) { box.hidden = true; clearTimeout(expiryTimer); return; }
    const rec = S.session ? await knownSession() : null;
    if (my !== paintSeq || S.online !== false) return;
    clear(box);
    const say = (t) => box.appendChild(document.createTextNode(" " + t));
    box.appendChild(el("strong", { text: "Offline:" }));
    say(`the forms server cannot be reached${S.offlineSince ? " (since " + fmtDateTime(new Date(S.offlineSince)) + ")" : ""}.`);
    if (!S.session) {
      say("Signing in needs the server. Entries already in this browser are kept until they are sent.");
    } else {
      const login = S.session.login, until = rec && rec.login === login ? rec.expires_at : null;
      if (until && Date.now() < until) {
        say(`New entries are kept in this browser, as ${login}, until ${fmtDateTime(new Date(until))}: the end of this sign-in as the server last stated it. They are sent when the server answers and ${login} is signed in.`);
      } else {
        box.appendChild(el("strong", { text: ` The sign-in of ${login} ${until ? "ended at " + fmtDateTime(new Date(until)) : "is no longer valid in this browser"}` }));
        say("(as the server last stated it), so nothing new can be entered until you sign in again, which needs the server. Entries already in this browser are kept.");
      }
      const at = shownAsOf();
      say(at ? `Using templates and subjects as of ${fmtDateTime(new Date(at))}, as read in this browser.` : "Only the subjects and forms opened in this browser while the server could be reached can be used.");
    }
    if (SW.fromCache) say(`This page is the copy kept in this browser${SW.savedAt && parseTs(SW.savedAt) ? ", saved " + fmtDateTime(parseTs(SW.savedAt)) : ""}.`);
    box.appendChild(document.createTextNode(" "));
    box.appendChild(helpLink("forms.unsent.offline", null, "Help: working offline"));
    box.hidden = false;
    armExpiry();
  }

  // --------------------------------------------------------------- sign-in
  function signedOut(why) {
    if (!S.session) return;
    S.session = null;
    showSignedOut(why || "You were signed out. Sign in again; anything not yet sent is kept in this browser.");
  }
  function showSignedOut(msg) {
    $("tabs").hidden = true; $("btn-logout").hidden = true; $("who").textContent = "";
    takeViewsAway();
    $("view-login").hidden = false;
    const e = $("login-error");
    e.hidden = !msg; e.textContent = msg || "";
    loginHelp(msg ? "forms.signed-out" : null); paintHelp();
    $("login-name").value = lsGet("caraslab-forms-login", "");
    ($("login-name").value ? $("login-pass") : $("login-name")).focus();
    paintOffline();
  }
  // What is shown belongs to the login that read it. Whoever signs out, or
  // whose sign-in ends, leaves nothing of it in the document: the views, and
  // a dialog that is open, are taken out of it (AWAY) until the next
  // sign-in. The same login finds them as they were, with what was typed in
  // a form or a dialog and not saved yet; for another login, and after an
  // explicit sign-out, they are emptied first (forgetShown).
  function takeViewsAway() {
    $("toast").hidden = true; $("toast").textContent = "";
    for (const v of Object.keys(VIEWS)) AWAY.appendChild($("view-" + v)).hidden = true;
    const d = document.getElementById("dialog");
    if (d.open && !AWAY.getElementById("dialog")) { d.replaceWith(el("dialog", { id: "dialog" })); AWAY.appendChild(d); }
  }
  // SAME: the login is the one that left them.
  function putViewsBack(same) {
    const held = AWAY.getElementById("dialog");
    if (held && !same) { held.remove(); held.onclose(); } // as when it is closed: nothing was chosen
    for (const v of Object.keys(VIEWS)) document.querySelector("main").appendChild($("view-" + v));
    if (held && same) {
      const now = document.getElementById("dialog");
      if (now.open) now.close();
      now.replaceWith(held);
      held.removeAttribute("open");
      setTimeout(() => { if (held.isConnected) held.showModal(); }, 0); // (over what the sign-in draws and gives the focus)
    }
  }
  // Empty every view: a sign-in as another login starts from an empty page.
  // An answer still on its way for one of them is then dropped.
  function forgetShown() {
    S.epoch++;
    for (const v of Object.values(VIEWS)) v.forget();
  }
  // OFFLINE: the sign-in is the browser's as last stated (restoreOffline);
  // the server has not confirmed it since this page opened.
  async function signedIn(sess, offline) {
    const same = S.shownLogin === sess.login;
    if (!same) forgetShown();
    putViewsBack(same);
    S.shownLogin = sess.login;
    S.session = Object.assign({}, sess, { offline: !!offline });
    if (!offline) { lsSet("caraslab-forms-login", sess.login); lsSet("caraslab-forms-logout-pending", ""); keepProfile(sess); }
    $("view-login").hidden = true; $("tabs").hidden = false; $("btn-logout").hidden = false;
    $("who").textContent = sess.person_name ? `${sess.person_name} (${sess.login})` : sess.login;
    if (sess.warning) banner(sess.warning);
    if (sess.csv === false) banner("This server writes no CSV files (started with --no-csv); entries go to the database only.");
    showView(S.view || "enter");
    paintOffline();
    const items = await refreshOutboxCount();
    if (!offline && items.some((i) => i.login === sess.login && i.state !== "held")) flush();
    const held = items.filter((i) => i.login === sess.login && i.state === "held").length;
    if (held && !offline) toast(`${held} imported entr${held === 1 ? "y waits" : "ies wait"} for you to check and send ${held === 1 ? "it" : "them"} (Unsent tab).`, "warn");
  }
  // A page opened while the server cannot be reached: the browser's sign-in
  // as the server last stated it, while it has not ended. Returns whether
  // the page is signed in so.
  async function restoreOffline() {
    if (lsGet("caraslab-forms-logout-pending", "")) return false;
    const rec = await knownSession();
    if (!rec || !(rec.expires_at > Date.now())) return false;
    const prof = (await cxGet("profile:" + rec.login).catch(() => null)) || {};
    await signedIn({ signed_in: true, login: rec.login, person_id: prof.person_id || null, person_name: prof.person_name || null, can_write: prof.can_write !== false, csv: prof.csv }, true);
    return true;
  }
  // Beside the sign-in's message: why the page signed out, or what a message means.
  function loginHelp(topic) {
    $("login-help").hidden = !topic;
    if (topic) $("login-help-link").dataset.help = topic;
  }
  async function doLogin(ev) {
    ev.preventDefault();
    const err = $("login-error");
    err.hidden = true; loginHelp(null); paintHelp();
    // another login starts from an empty page (signedIn); this one's form,
    // left when its sign-in ended, is still there
    const login = $("login-name").value.trim();
    if (S.shownLogin && login !== S.shownLogin && !(await leave(EVERY_WORK, null, `It was typed as ${S.shownLogin}, and signing in as ${login} discards it.`))) {
      err.textContent = `Not signed in. What was typed as ${S.shownLogin} is still here: sign in as ${S.shownLogin} to save it.`;
      err.hidden = false;
      return;
    }
    await completeLogout();
    try {
      const sess = await api("POST", "api/login", { login, password: $("login-pass").value });
      $("login-pass").value = "";
      await signedIn(sess);
    } catch (e) {
      err.textContent = e instanceof NetError ? "The forms server cannot be reached; signing in needs it." : e.message;
      err.hidden = false;
      loginHelp("forms.messages"); paintHelp();
    }
  }
  // An explicit sign-out ends the server's session and deletes what this
  // browser kept for offline use (the context store). When the server
  // cannot be reached, the sign-out is completed with it later: until then
  // the page does not use the browser's sign-in (logout-pending).
  async function doLogout() {
    if (!(await leave(EVERY_WORK, null, "Signing out discards it."))) return;
    const mine = (await obAll()).filter((i) => S.session && i.login === S.session.login);
    if (mine.length && !(await confirmDialog("Sign out?", `${mine.length} entr${mine.length === 1 ? "y has" : "ies have"} not been sent yet. They stay in this browser and are sent the next time you sign in here.`, "Sign out", "forms.sign-out"))) return;
    lsSet("caraslab-forms-logout-pending", "1");
    await completeLogout();
    await cxClear().catch(() => { /* nothing kept to clear */ });
    S.known = null;
    forgetShown();
    S.session = null; S.shownLogin = null;
    showSignedOut("");
  }
  async function completeLogout() {
    if (!lsGet("caraslab-forms-logout-pending", "")) return;
    try { await api("POST", "api/logout", {}, null, PROBE_TIMEOUT_MS); lsSet("caraslab-forms-logout-pending", ""); } catch (e) { /* completed when the server answers */ }
  }

  // ------------------------------------------------------------------- help
  // Links to the lab's wiki (forms.md §2). HELP_TOPICS is the one table of
  // them, topic -> "Page#heading"; tests/check_wiki.py holds it equal to
  // wiki/help-topics.json. A link is a real <a href> with its topic in
  // data-help, in a new tab, and carries nothing of what is shown. The base
  // is the server's --help-url, stated by api/session before anyone signs in
  // and kept for a page opened while the server is down; "" switches every
  // link off. A new dialog or view gets a topic.
  const HELP_DEFAULT = "https://github.com/dstolz/CarasLabDB/wiki";
  // HELP-TOPICS
  const HELP_TOPICS = {
    "forms": "Entering-a-Session",
    "forms.sign-in": "Signing-In#sign-in",
    "forms.signed-out": "Signing-In#when-the-page-signs-you-out",
    "forms.sign-out": "Signing-In#sign-out",
    "forms.enter": "Entering-a-Session",
    "forms.enter.subject": "Entering-a-Session#choose-the-subject",
    "forms.enter.form": "Entering-a-Session#choose-or-add-a-form",
    "forms.enter.time": "Entering-a-Session#session-time-and-label",
    "forms.enter.fields": "Entering-a-Session#fields",
    "forms.enter.tags": "Entering-a-Session#tags-on-an-entry",
    "forms.enter.save": "Entering-a-Session#save-the-entry",
    "forms.enter.leave": "Entering-a-Session#leave-a-form",
    "forms.projects": "Locked-Projects#lock-or-unlock-a-project",
    "forms.unsent": "Unsent-Entries",
    "forms.unsent.states": "Unsent-Entries#what-the-states-mean",
    "forms.unsent.offline": "Unsent-Entries#when-the-server-cannot-be-reached",
    "forms.unsent.refused": "Unsent-Entries#refused-entries",
    "forms.unsent.version": "Unsent-Entries#an-entry-made-on-another-version",
    "forms.unsent.discard": "Unsent-Entries#discard-an-unsent-item",
    "forms.unsent.import": "Unsent-Entries#import-a-downloaded-file",
    "forms.entries": "Correcting-and-Withdrawing",
    "forms.correct": "Correcting-and-Withdrawing#correct-an-entry",
    "forms.correct.later": "Correcting-and-Withdrawing#fields-added-since",
    "forms.note": "Correcting-and-Withdrawing#change-the-note-or-the-tags",
    "forms.withdraw": "Correcting-and-Withdrawing#withdraw-an-entry",
    "forms.conflict": "Correcting-and-Withdrawing#when-somebody-changed-it-too",
    "forms.plot": "Plot-Over-Sessions",
    "forms.plot.compare": "Plot-Over-Sessions#compare-with-other-subjects",
    "forms.baseline": "Baseline-Weight#set-the-baseline-weight",
    "forms.weight": "Baseline-Weight#what-the-colours-mean",
    "forms.colony": "Colony-and-Protocols",
    "forms.colony.protocols": "Colony-and-Protocols#protocols",
    "forms.colony.numbers": "Colony-and-Protocols#approved-numbers",
    "forms.colony.assignments": "Colony-and-Protocols#animals-on-protocols",
    "forms.colony.pairs": "Colony-and-Protocols#breeder-pairs",
    "forms.colony.litters": "Colony-and-Protocols#litters",
    "forms.colony.pups": "Colony-and-Protocols#pups",
    "forms.colony.conflict": "Colony-and-Protocols#when-a-record-changed-meanwhile",
    "forms.templates": "Form-Templates",
    "forms.templates.build": "Form-Templates#build-a-template",
    "forms.templates.publish": "Form-Templates#publish-a-version",
    "forms.templates.versions": "Form-Templates#versions-and-subjects",
    "forms.templates.changing": "Form-Templates#change-a-form-during-a-project",
    "forms.templates.moved": "Form-Templates#who-is-on-which-version",
    "forms.templates.tags": "Form-Templates#tags-for-entries",
    "forms.templates.retire": "Form-Templates#retire-a-template",
    "forms.csv": "CSV-Files",
    "forms.csv.codebook": "CSV-Files#the-codebook",
    "forms.messages": "Messages-and-What-to-Do#on-the-forms-page",
    "forms.shortcuts": "Keyboard-Shortcuts#forms-page-shortcuts",
    "transition.members": "Master-Log-for-Members",
  };
  // HELP-TOPICS-END
  let helpBase = lsGet("caraslab-forms-help", HELP_DEFAULT);
  function setHelpBase(sess) {
    if (!sess || typeof sess.help_url !== "string") return;
    helpBase = sess.help_url;
    lsSet("caraslab-forms-help", helpBase);
    paintHelp();
  }
  function pointHelp(a) {
    a.hidden = helpBase === "";
    if (a.hidden) a.removeAttribute("href");
    else a.setAttribute("href", helpBase.replace(/\/+$/, "") + "/" + HELP_TOPICS[a.dataset.help]);
  }
  function helpLink(topic, cls, text) {
    const a = el("a", { class: "help-link" + (cls ? " " + cls : ""), target: "_blank", rel: "noopener noreferrer", title: "Help on the lab's wiki (opens in a new tab)", dataset: { help: topic }, text: text || "Help" });
    pointHelp(a);
    return a;
  }
  // The topic of what is on the screen.
  function viewTopic() {
    if (!S.session) return "forms.sign-in";
    if (S.view === "templates") return S.builder ? "forms.templates.build" : S.versions ? "forms.templates.moved" : "forms.templates";
    return S.view === "outbox" ? "forms.unsent" : S.view === "colony" ? "forms.colony" : "forms.enter";
  }
  // The header's link follows the view; every link follows the base.
  function paintHelp() {
    $("help-top").dataset.help = viewTopic();
    for (const a of document.querySelectorAll("a[data-help]")) pointHelp(a);
  }
  // F1: the help of the dialog on top, else of the view.
  function openHelp() {
    if (helpBase === "") return;
    const over = [...document.querySelectorAll("dialog[open]")].pop();
    const a = (over && over.querySelector("a.dialog-help")) || $("help-top");
    if (a.href) window.open(a.href, "_blank", "noopener,noreferrer");
  }

  // ----------------------------------------------------------------- views
  // Every view, in the order of the tabs (Alt+1, ...), with how to empty it
  // of what was read, and of what is known of it, when its reader has gone.
  // This is the one list of them: a view added here is hidden, taken away
  // and emptied with the others.
  const VIEWS = {
    enter: { forget() {
      ++pickSeq; ++sfSeq; ++searchSeq; ++P.seq;
      S.subject = null; S.subjectAt = null; S.ctx = null; S.ctxAt = null; S.sfId = null; S.edit = null; S.inst = null; S.typedWeight = null;
      S.entries = []; S.entryColumns = []; S.entryVersions = {}; S.entriesMore = false; S.entriesFor = null;
      P.key = null; P.data = null; P.error = null; P.pending = null;
      T.tags = []; T.byTag = new Map(); T.namespaces = new Map(); T.at = 0;
      for (const id of ["subject-panel", "entry-panel", "plot-panel", "history-panel", "subject-results"]) { clear($(id)).hidden = true; }
      $("subject-results")._rows = [];
      $("subject-search").value = "";
    } },
    templates: { forget() {
      S.templates = []; S.builder = null; S.versions = null; S.saveAction = null;
      clear($("template-list")).hidden = false;
      clear($("form-versions")).hidden = true;
      clear($("builder")).hidden = true;
    } },
    outbox: { forget() { clear($("outbox-list")); } },
    colony: { forget() { CO.data = null; CO.filter = ""; CO.full = false; clear($("colony-body")); } },
  };
  function showView(v) {
    S.view = v;
    for (const name of Object.keys(VIEWS)) {
      $("view-" + name).hidden = name !== v;
      const t = document.querySelector(`.tab[data-view="${name}"]`);
      if (t) t.classList.toggle("active", name === v);
    }
    if (v === "templates") { if (S.versions && !S.builder) loadVersions(); else loadTemplates(); }
    if (v === "outbox") refreshOutboxCount();
    if (v === "colony") loadColony();
    if (v === "enter" && !S.subject) $("subject-search").focus();
    paintHelp();
  }

  // ------------------------------------------------------- subject search
  let searchSeq = 0, activeResult = -1;
  async function searchSubjects() {
    const box = $("subject-search"), list = $("subject-results");
    const text = box.value.trim();
    const my = ++searchSeq;
    if (!text) { list.hidden = true; return; }
    let rows, kept = false;
    try {
      if (S.online === false) throw new NetError("offline");
      rows = (await api("GET", "api/subjects" + q({ q: text }))).subjects;
    } catch (e) {
      if (!(e instanceof NetError)) return;
      rows = await keptSubjects(text); kept = true;
    }
    if (my !== searchSeq) return;
    clear(list);
    activeResult = rows.length ? 0 : -1;
    rows.forEach((r, i) => {
      list.appendChild(el("li", { class: i === 0 ? "active" : null, onmousedown: (e) => { e.preventDefault(); pickSubject(r.subject_id); } },
        el("strong", { text: r.subject_id }), " ",
        el("span", { class: "muted", text: [r.project, r.species, r.sex].filter(Boolean).join(" · ") }),
        r.is_endpointed ? el("span", { class: "chip warn", text: "endpoint" }) : null));
    });
    if (!rows.length) list.appendChild(el("li", { class: "muted", text: kept ? "No subject opened in this browser matches." : "No subject matches." }));
    if (kept) list.appendChild(el("li", { class: "muted small note", text: "Offline: only the subjects opened in this browser while the server could be reached are listed." }));
    list.hidden = false;
    list._rows = rows;
  }
  function searchKeys(e) {
    const list = $("subject-results");
    const rows = list._rows || [];
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      if (!rows.length) return;
      e.preventDefault();
      activeResult = (activeResult + (e.key === "ArrowDown" ? 1 : rows.length - 1)) % rows.length;
      [...list.children].forEach((li, i) => li.classList.toggle("active", i === activeResult));
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (rows[activeResult]) pickSubject(rows[activeResult].subject_id);
    } else if (e.key === "Escape") {
      list.hidden = true;
    }
  }

  // Only the latest pick is shown: an answer to an earlier one (boot's
  // reopening of the last subject, a quick second pick) that arrives later
  // is dropped, as is a form selection made before the latest pick's answer.
  let pickSeq = 0;
  async function pickSubject(id) {
    $("subject-results").hidden = true;
    const stay = () => { $("subject-search").value = S.subject ? S.subject.subject.subject_id : ""; };
    const left = await leaveForm();
    if (!left) { stay(); return; }
    const my = ++pickSeq;
    $("subject-search").value = id;
    let r;
    try {
      r = await readThrough("api/subject" + q({ subject: id }), "subject:" + id);
    } catch (e) {
      if (my !== pickSeq) return;
      toast(e instanceof NetError ? `The server cannot be reached, and ${id} has not been opened in this browser while it could be, so it cannot be used offline.` : e.message, "error");
      return;
    }
    if (my !== pickSeq) return;
    if (!(await leaveForm(left))) { stay(); return; } // typed on while it was read
    if (my !== pickSeq) return;
    ++sfSeq;
    S.subject = r.data; S.subjectAt = r.at; S.subjectKept = r.kept;
    lsSet("caraslab-forms-subject", id);
    S.sfId = null; S.ctx = null; S.edit = null; S.inst = null; S.typedWeight = null;
    renderSubject();
    $("entry-panel").hidden = true; $("plot-panel").hidden = true; $("history-panel").hidden = true;
    paintOffline();
    // Open the form used last for this subject, or its only one.
    const open = S.subject.subject_forms.filter((f) => !f.retired_at);
    const last = lsGet("caraslab-forms-sf:" + id, "");
    const pick = open.find((f) => String(f.subject_form_id) === last) || (open.length === 1 ? open[0] : null);
    if (pick) selectSubjectForm(String(pick.subject_form_id));
    if (!r.kept) keepForms(id, open.filter((f) => f !== pick));
  }

  // Read and keep the subject's other forms, so that they can be filled in
  // offline too; one at a time, after the page has what it shows.
  async function keepForms(id, forms) {
    await new Promise((res) => setTimeout(res, 1500));
    for (const f of forms) {
      if (!S.session || S.online === false || !S.subject || S.subject.subject.subject_id !== id) return;
      const key = "context:" + f.subject_form_id;
      const rec = await cxGet(key).catch(() => null);
      if (rec && Date.now() - rec.as_of < 600000) continue;
      try { await fetchAndKeep("api/context" + q({ subject_form: String(f.subject_form_id) }), key); } catch (e) { return; }
    }
  }

  // Read the subject again from the server (never from the kept copy, which
  // may be older than what is shown).
  async function reloadSubject() {
    if (!S.subject) return;
    const my = pickSeq, id = S.subject.subject.subject_id;
    try {
      const r = await fetchAndKeep("api/subject" + q({ subject: id }), "subject:" + id);
      if (my !== pickSeq || !S.subject || S.subject.subject.subject_id !== id) return; // another subject picked since
      S.subject = r.data; S.subjectAt = r.at; S.subjectKept = false;
      renderSubject(); paintOffline();
    } catch (e) { /* keep */ }
  }

  function renderSubject() {
    const p = clear($("subject-panel"));
    p.hidden = false;
    const s = S.subject.subject;
    const card = el("div", { class: "card", id: "subject-card" });
    card.appendChild(el("div", { class: "row between gap" },
      el("h2", { text: s.subject_id }),
      el("span", { class: "muted" }, [s.species, s.sex !== "U" ? (s.sex === "F" ? "female" : "male") : "sex unknown"].filter(Boolean).join(" · ") + " · ",
        badgeImg(s.project_badge, s.project), "project " + s.project, lockIcon(s.project_lock))));
    if (S.subjectKept) card.appendChild(el("div", { class: "small muted kept-note", text: `As read in this browser at ${fmtDateTime(new Date(S.subjectAt))}: the server cannot be reached.` }));
    if (s.is_endpointed) card.appendChild(el("div", { class: "alert error", text: `This subject has an endpoint event (${fmtDateTime(s.endpoint_at)}). Check that you have the right animal.` }));
    if (S.subject.baseline) card.appendChild(baselineLine());
    card.appendChild(el("div", { class: "row gap weight-line", id: "weight-line" }));
    const forms = S.subject.subject_forms;
    if (forms.length) {
      const list = el("div", { class: "sf-list" });
      for (const f of forms) {
        const id = String(f.subject_form_id);
        const upgrade = f.latest_version > f.form_version && !f.retired_at;
        list.appendChild(el("div", { class: "sf" + (id === S.sfId ? " selected" : "") },
          el("div", { class: "title" }, badgeImg(f.project_badge, f.project, "lg"), f.form_label),
          el("div", { class: "small muted", text: `${f.form_name} · v${f.form_version} · project ${f.project}` }, lockIcon(f.project_lock)),
          el("div", { class: "small", text: `${f.n_entries} entr${f.n_entries === 1 ? "y" : "ies"}${f.last_entry_at ? ", last " + fmtDateTime(f.last_entry_at) : ""}` }),
          f.retired_at ? el("div", { class: "chip", text: "retired" }) : null,
          f.form_retired_at ? el("div", { class: "chip warn", text: "template retired" }) : null,
          el("div", { class: "actions" },
            !f.retired_at ? el("button", { type: "button", class: id === S.sfId ? "primary" : null, onclick: () => selectSubjectForm(id), text: "Fill in" }) : null,
            upgrade ? el("button", { type: "button", onclick: () => changeVersion(f, f.latest_version), text: `Use v${f.latest_version}` }) : null,
            f.latest_version > 1 && !f.retired_at ? el("button", { type: "button", class: "link", title: "Use another version of the template, an earlier one too", onclick: () => changeVersion(f), text: "Version…" }) : null,
            el("button", { type: "button", class: "link", onclick: () => setSubjectFormRetired(f, !f.retired_at), text: f.retired_at ? "Use again" : "Retire" }))));
      }
      card.appendChild(list);
    } else {
      card.appendChild(el("p", { class: "muted", text: "This subject has no forms yet. Add one from a template." }));
    }
    card.appendChild(addFormRow());
    card.appendChild(helpLink("forms.enter.form", null, "Help: choosing or adding a form"));
    p.appendChild(card);
    paintWeight();
  }

  function addFormRow() {
    const wrap = el("div", { class: "row gap" });
    const tplSel = el("select", { "aria-label": "Template" }, el("option", { value: "", text: "Add a form from a template…" }));
    const projSel = el("select", { "aria-label": "Project" });
    const verSel = el("select", { "aria-label": "Version", hidden: true });
    const btn = el("button", { type: "button", text: "Add", disabled: true });
    let forms = [];
    const fill = async () => {
      try {
        const [f, projects] = await Promise.all([api("GET", "api/forms"), api("GET", "api/projects")]);
        forms = f.forms.filter((x) => !x.retired_at && x.latest_version);
        for (const x of forms) tplSel.appendChild(el("option", { value: x.name, text: `${x.label} (${x.name})` }));
        const home = String(S.subject.subject.project_id);
        for (const pr of projects.projects) projSel.appendChild(el("option", { value: String(pr.project_id), selected: String(pr.project_id) === home, text: pr.name + (String(pr.project_id) === home ? " (the subject's project)" : "") + (pr.is_active ? "" : " (inactive)") + (pr.project_lock ? " (locked)" : "") }));
      } catch (e) { /* offline: nothing to add */ }
    };
    // The version the subject gets: the one most of the project's subject
    // forms on the template use (of two as many, the newer), so that a subject
    // added during an experiment is asked what the others are; the newest when
    // the project has none.
    const versions = () => {
      const f = forms.find((x) => x.name === tplSel.value);
      clear(verSel).hidden = !f;
      btn.disabled = !f;
      if (!f) return;
      const here = new Map(f.in_use.filter((u) => String(u.project_id) === projSel.value).map((u) => [u.form_version, u.n]));
      let pick = f.latest_version, most = 0;
      for (const [v, n] of here) if (n > most || (n === most && v > pick)) { pick = v; most = n; }
      for (let v = f.latest_version; v >= 1; v--) {
        const n = here.get(v), say = [v === f.latest_version ? "newest" : null, n ? `${plural(n, "subject", "subjects")} of this project` : null].filter(Boolean).join("; ");
        verSel.appendChild(el("option", { value: String(v), selected: v === pick, text: `version ${v}${say ? ` (${say})` : ""}` }));
      }
    };
    fill();
    tplSel.addEventListener("change", versions);
    projSel.addEventListener("change", versions);
    btn.addEventListener("click", async () => {
      const sid = S.subject.subject.subject_id, at = pickSeq, sf = sfSeq, wanted = Number(verSel.value);
      btn.disabled = true;
      try {
        const out = await api("POST", "api/subject-form/add", { subject_id: sid, form_name: tplSel.value, project_id: projSel.value || null, form_version: wanted });
        await reloadSubject();
        // opened only if nothing else was picked meanwhile
        const open = at === pickSeq && sf === sfSeq;
        if (open) selectSubjectForm(String(out.subject_form_id));
        if (out.existing) toast(`${sid} has this form already${out.was_retired ? ": it is in use again" : ""}, on version ${out.form_version}.${out.form_version !== wanted ? ` "Version…" on its card changes that to version ${wanted}.` : ""}`, "warn");
        else if (!open) toast(`The form was added to ${sid}, on version ${out.form_version}.`);
      } catch (e) { btn.disabled = false; toast(e.message, "error"); }
    });
    for (const x of [tplSel, el("span", { class: "muted", text: "for project" }), projSel, verSel, btn]) wrap.appendChild(x);
    return el("div", { class: "actions" }, wrap);
  }

  // What differs between two versions, as the database says it
  // (lab.fn_form_changes): the builder, the versions of a template and every
  // move show this list. A row the database marks (asks) changes what data
  // already there means, or takes a warning away.
  function changesList(rows, none) {
    if (!rows.length) return el("p", { class: "muted", text: none });
    return el("ul", { class: "changes" }, rows.map((c) => el("li", { class: c.asks ? "asks" : null, text: c.message })));
  }
  async function changesBetween(name, from, to) {
    return (await api("GET", "api/form/changes" + q({ name, from, to }))).changes;
  }

  // Have one subject form use version TARGET of its template (left out: the
  // person chooses, an earlier one too). It names the version this page
  // shows: when someone has moved the form since, nothing is changed, and the
  // card is read again.
  async function changeVersion(f, target) {
    const box = el("div", { id: "version-changes" });
    const sel = target ? null : el("select", { "aria-label": "Version" }, Array.from({ length: f.latest_version }, (_, i) => f.latest_version - i)
      .map((v) => el("option", { value: String(v), text: `version ${v}${v === f.latest_version ? " (newest)" : ""}${v === f.form_version ? " (in use now)" : ""}` })));
    if (sel) sel.value = String(f.form_version);
    const wanted = () => target || Number(sel.value);
    let ok = null, seq = 0;
    const show = async () => {
      const v = wanted(), my = ++seq;
      ok.disabled = v === f.form_version;
      clear(box);
      if (v === f.form_version) return;
      let rows;
      try { rows = await changesBetween(f.form_name, f.form_version, v); } catch (e) { rows = null; }
      if (my !== seq) return;
      clear(box).appendChild(rows ? el("div", null, el("h3", { text: `What changes from version ${f.form_version} to version ${v}` }), changesList(rows, "Nothing.")) : el("p", { class: "muted", text: "What changes could not be read from the server." }));
    };
    const go = await openDialog((d, done) => {
      d.appendChild(el("h2", { text: target ? `Use version ${target}?` : `Which version of ${f.form_label}?` }));
      d.appendChild(el("p", { text: `New entries on this subject's "${f.form_label}" (${f.subject_id}, project ${f.project}) will use ${target ? `version ${target}` : "the version chosen"} of the template. Entries already made keep the version they were made on.` }));
      if (sel) d.appendChild(el("label", null, "Version", sel));
      d.appendChild(box);
      ok = el("button", { type: "button", class: "primary", text: "Use it", onclick: () => done(true) });
      d.appendChild(el("div", { class: "actions" }, ok, el("button", { type: "button", text: "Cancel", onclick: () => done(false) })));
      if (sel) sel.addEventListener("change", show);
      show();
      setTimeout(() => (sel || ok).focus(), 0);
    }, "forms.templates.versions");
    if (go !== true) return;
    const version = wanted(), id = String(f.subject_form_id);
    const shown = S.sfId === id, left = shown ? await leaveForm() : null;
    if (shown && !left) return;
    try {
      await api("POST", "api/subject-form/update", { subject_form_id: id, form_version: version, expect_form_version: f.form_version });
      await reloadSubject();
      if (S.sfId === id) selectSubjectForm(S.sfId, false, left);
      toast(`${f.subject_id} uses version ${version} of ${f.form_label} from now on.`);
    } catch (e) {
      toast(e.message + (e.data && e.data.code === "version_changed" ? " The card shows the version in use now." : ""), "error");
      if (e.data && e.data.code === "version_changed") versionMoved();
    }
  }
  // The version of the form on the screen may have changed (moved here, or by
  // someone else): read the subject again. A form nothing was typed in is
  // drawn again on the version in use; one being filled in stays as it is, and
  // says so (inst.sayMoved).
  async function versionMoved() {
    await reloadSubject();
    const inst = S.inst, f = S.subject && S.sfId ? S.subject.subject_forms.find((x) => String(x.subject_form_id) === S.sfId) : null;
    if (!f || !inst || inst.ed.mode !== "new" || String(inst.ctx.subject_form.subject_form_id) !== S.sfId) return;
    if (f.form_version === inst.ed.bundle.version) { inst.sayMoved(null); return; }
    if (inst.touched || inst.saving || inst.ed.from) inst.sayMoved(f.form_version);
    else selectSubjectForm(S.sfId, true);
  }
  async function setSubjectFormRetired(f, retired) {
    const shown = retired && S.sfId === String(f.subject_form_id), left = shown ? await leaveForm() : null;
    if (shown && !left) return;
    try {
      await api("POST", "api/subject-form/update", { subject_form_id: String(f.subject_form_id), retired });
      if (retired && S.sfId === String(f.subject_form_id) && await leaveForm(left)) { S.sfId = null; S.inst = null; S.typedWeight = null; $("entry-panel").hidden = true; $("plot-panel").hidden = true; $("history-panel").hidden = true; }
      await reloadSubject();
      if (!retired) toast(`In use again, on version ${f.form_version} of ${f.form_label}${f.latest_version > f.form_version ? ` (the newest is version ${f.latest_version})` : ""}.`);
    } catch (e) { toast(e.message, "error"); }
  }

  // ------------------------------------------------------ locked projects
  // A project can be locked (forms.md §2.5): nothing in it can then be
  // changed, from any program, until the lock is removed. The database refuses
  // the writes (lab.fn_project_lock_guard); the page only shows a lock and sets
  // or removes it, through lab.fn_lock_project / fn_unlock_project. It needs the
  // server (no outbox). A removal names the lock that was shown, and is refused
  // when there is another one by then.
  // Show the locks of PROJECTS (an api/projects answer) on what is on the
  // screen, without redrawing the form being filled in.
  function applyLocks(projects) {
    const of = new Map(projects.map((p) => [String(p.project_id), p.project_lock]));
    const put = (r) => { if (of.has(String(r.project_id))) r.project_lock = of.get(String(r.project_id)); };
    if (S.ctx) { put(S.ctx.subject_form); put(S.ctx.subject); if (S.inst && S.inst.sayLocked) S.inst.sayLocked(); }
    if (S.subject) { put(S.subject.subject); S.subject.subject_forms.forEach(put); renderSubject(); }
  }
  async function projectsDialog() {
    let projects;
    try { projects = (await api("GET", "api/projects")).projects; } catch (e) {
      toast(e instanceof NetError ? "The server cannot be reached; projects are locked and unlocked when it answers again." : e.message, "error");
      return;
    }
    applyLocks(projects);
    await openDialog((d, done) => {
      const body = el("tbody"), msg = el("div", { class: "error small", role: "alert" });
      const show = () => {
        clear(body);
        for (const p of projects) {
          const lock = p.project_lock;
          body.appendChild(el("tr", { dataset: { project: String(p.project_id) } },
            el("td", null, p.name, lockIcon(lock), p.is_active ? null : el("span", { class: "small muted", text: " (inactive)" })),
            el("td", { class: "small" }, lock ? lockText(lock) : ""),
            el("td", null, el("button", { type: "button", text: lock ? "Unlock…" : "Lock…", onclick: () => change(p) }))));
        }
        if (!projects.length) body.appendChild(el("tr", null, el("td", { class: "muted", text: "There is no project." })));
      };
      const change = async (p) => {
        const lock = p.project_lock;
        msg.textContent = "";
        const note = await inputDialog(lock ? `Unlock ${p.name}` : `Lock ${p.name}`,
          lock ? `${sentence(lockText(lock))} Without the lock, the project can be changed again by every member. Note (optional): why it is unlocked.`
            : "While it is locked, nothing in the project can be added, changed, corrected or withdrawn, by anyone and from any program: its subjects, sessions, entries, files, tags and values. Any member can remove the lock. Files are still checked for damage. Note (optional): why it is locked.",
          "", false, lock ? "Unlock" : "Lock", "forms.projects");
        if (note === null) return;
        try {
          projects = (await api("POST", "api/project/lock", { project_id: p.project_id, locked: !lock, note: note.trim() ? note : null, expect_lock_id: lock ? lock.lock_id : null })).projects;
          toast(lock ? `${p.name} is unlocked.` : `${p.name} is locked.`);
        } catch (e) {
          msg.textContent = e instanceof NetError ? "The server did not answer, so it is not known whether this was done. The list shows it once the server answers: close this and open it again." : sentence(e.message);
          try { projects = (await api("GET", "api/projects")).projects; } catch (x) { /* as last read */ }
        }
        applyLocks(projects);
        show();
      };
      show();
      d.appendChild(el("h2", { text: "Projects" }));
      d.appendChild(el("p", { class: "muted", text: "Lock a project that must not change any more, such as one that is published." }));
      d.appendChild(el("div", { class: "table-wrap projects-table" }, el("table", null,
        el("thead", null, el("tr", null, el("th", { text: "Project" }), el("th", { text: "Lock" }), el("th"))), body)));
      d.appendChild(msg);
      d.appendChild(el("div", { class: "actions" }, el("button", { type: "button", text: "Close", onclick: () => done(null) })));
    }, "forms.projects");
  }

  // ------------------------------------------------------ baseline weight
  // The subject's baseline weight (design_docs/forms.md §2.3): the subject
  // variable "baseline weight", which the "% of baseline" at the top of a
  // form, the clients' husbandry grid and the rigs read. Setting a new one
  // appends a value through lab.fn_set_variable; every earlier one stays in
  // the log with who set it and when. It needs the server (no outbox), and a
  // change names the latest value the dialog showed: the server refuses it
  // when there is another one by then, so it never replaces a value nobody
  // saw, and a second press after a lost reply writes nothing.
  const BASELINE = "baseline weight";
  function withUnits(value, units) { return units ? `${value} ${units}` : value; }
  function whoSet(r) { return r.set_by || r.set_login || ""; }
  function baselineLine() {
    const cur = S.subject.baseline.current;
    return el("div", { class: "row gap baseline-line" },
      el("span", { class: "muted", text: "Baseline weight" }),
      el("strong", { text: cur ? withUnits(cur.value, cur.units) : "not set" }),
      cur ? el("span", { class: "small muted", text: `set ${fmtDateTime(cur.set_at)}${whoSet(cur) ? " by " + whoSet(cur) : ""}` }) : null,
      el("button", { type: "button", class: "link", text: cur ? "Change…" : "Set…", title: "Set a new baseline weight; the earlier ones are kept", onclick: editBaseline }));
  }
  // Show B (an api/baseline answer) wherever the page shows the baseline: the
  // subject card and, without redrawing the form being filled in, its header.
  function applyBaseline(b) {
    if (S.subject && S.subject.subject.subject_id === b.subject_id) { S.subject.baseline = b; renderSubject(); }
    if (S.ctx && S.ctx.subject.subject_id === b.subject_id) {
      if (b.current) S.ctx.subject_variables[BASELINE] = b.current;
      else delete S.ctx.subject_variables[BASELINE];
      const old = document.querySelector("#entry-panel .header-card");
      if (old && S.edit) old.replaceWith(renderHeaderCard(S.edit.bundle.definition));
    }
  }
  async function editBaseline() {
    const subj = S.subject.subject, sid = subj.subject_id;
    let b;
    try { b = await api("GET", "api/baseline" + q({ subject: sid })); } catch (e) {
      toast(e instanceof NetError ? "The server cannot be reached; set the baseline weight when it answers again." : e.message, "error");
      return;
    }
    applyBaseline(b);
    const out = await openDialog((d, done) => {
      d.appendChild(el("h2", { text: `Baseline weight of ${sid}` }));
      d.appendChild(el("p", { class: "muted", text: "The subject's weights are compared with its baseline (the % of baseline at the top of a form). A new baseline applies from now on; every earlier one is kept, with who set it and when." }));
      const now = el("div"), hist = el("div");
      const value = el("input", { type: "text", inputmode: "decimal", autocomplete: "off", spellcheck: "false" });
      const note = el("input", { type: "text", autocomplete: "off", placeholder: "for example: re-established after water restriction ended" });
      const unitsText = el("span");
      const msg = el("div", { class: "error small", role: "alert" });
      const save = el("button", { type: "button", class: "primary", text: "Set baseline" });
      const show = () => {
        const cur = b.current;
        clear(now);
        now.appendChild(el("p", null, el("strong", { text: cur ? `Now: ${withUnits(cur.value, cur.units)}` : "No baseline weight is set." }),
          cur ? el("span", { class: "muted", text: `, set ${fmtDateTime(cur.set_at)}${whoSet(cur) ? " by " + whoSet(cur) : ""}${cur.note ? " (" + cur.note + ")" : ""}` }) : null));
        const lw = S.subject.latest_weight;
        now.appendChild(el("p", { class: "small muted", text: lw ? `Latest weight: ${withUnits(lw.value, lw.units)}, ${fmtDateTime(lw.occurred_at)} (${weightSource(lw)}).` : "No weight recorded." }));
        if (b.problem) now.appendChild(el("div", { class: "alert error", text: b.problem }));
        unitsText.textContent = b.units ? ` (${b.units})` : " (no units: taken as g)";
        value.disabled = note.disabled = save.disabled = !!b.problem;
        clear(hist);
        if (b.history.length) {
          hist.appendChild(el("h3", { text: "Every value, newest first" }));
          hist.appendChild(el("div", { class: "table-wrap baseline-history" }, el("table", null,
            el("thead", null, el("tr", null, el("th", { text: "Set" }), el("th", { text: "Baseline" }), el("th", { text: "By" }), el("th", { text: "Note" }))),
            el("tbody", null, b.history.map((h) => el("tr", null,
              el("td", { class: "small", text: fmtDateTime(h.set_at) }),
              el("td", { text: h.op === "unset" ? "(cleared)" : withUnits(h.value, b.units) }),
              el("td", { class: "small", text: whoSet(h) }),
              el("td", { class: "note-cell", text: h.note || "" })))))));
        }
      };
      const submit = async () => {
        if (save.disabled) return;
        const v = value.value.trim();
        let problem = null;
        if (!v) problem = "Enter the new baseline weight.";
        else if (!numberOk(v)) problem = `"${v}" is not a plain decimal number: write it like 70 or 70.5 (no exponent, leading zeros, "+", spaces or thousands separators).`;
        else if (cmpDecimal(v, "0") <= 0) problem = "A baseline weight must be more than 0.";
        msg.textContent = problem || "";
        markInvalid(value, !!problem);
        if (problem) { value.focus(); return; }
        save.disabled = true;
        try {
          done(await api("POST", "api/baseline", { subject_id: sid, value: v, note: note.value.trim() ? note.value : null, expect_value_id: b.latest_value_id }));
        } catch (e) {
          if (e instanceof ApiError && e.status === 409 && e.data.baseline) { b = e.data.baseline; applyBaseline(b); show(); }
          msg.textContent = e instanceof NetError
            ? "The server did not answer, so it is not known whether the baseline weight was set. Pressing Set baseline again is safe: it is refused if the first one arrived."
            : e.message;
          save.disabled = !!b.problem;
        }
      };
      save.addEventListener("click", submit);
      for (const inp of [value, note]) inp.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); submit(); } });
      show();
      d.appendChild(now);
      d.appendChild(el("label", null, "New baseline weight", unitsText, value));
      d.appendChild(el("label", null, "Note (optional)", note));
      d.appendChild(msg);
      d.appendChild(el("div", { class: "actions" }, save, el("button", { type: "button", text: "Cancel", onclick: () => done(null) })));
      d.appendChild(hist);
      setTimeout(() => value.focus(), 0);
    }, "forms.baseline");
    if (!out) return;
    applyBaseline(out.baseline);
    toast(`Baseline weight of ${sid} set to ${withUnits(out.baseline.current.value, out.baseline.current.units)}.`);
  }

  // -------------------------------------------- weight against baseline
  // The subject's card is orange while its latest weight is below 85% of
  // its current baseline weight, and red at 80% or lower (forms.md §2.3).
  // The latest weight is the newest, by session time, of: the latest on
  // record (api/subject's latest_weight: husbandry weights and the values of
  // the field a template marks body_weight), entries of the subject waiting
  // in the outbox, and the value typed in the open form's body-weight field
  // (once it is a value the form would save). A candidate that corrects the
  // one on record replaces it; at the same time, the typed value wins, then
  // a waiting entry. Weights and baselines are compared only in g (never in
  // kg or other units, which are said, not converted; nor a baseline whose
  // variable holds text), a baseline without
  // units taken as g (as the clients' husbandry grid and
  // subject cache take it, and the card says so), and exactly: on
  // the decimal text, as whole numbers (BigInt), never as JavaScript floats.
  const WEIGHT_LOW = 85n, WEIGHT_CRITICAL = 80n;
  const DEC_RE = /^-?[0-9]+(\.[0-9]+)?$/;
  const pow10 = (k) => 10n ** BigInt(k);
  // A decimal text as [its digits as a BigInt, its places]: "52.40" -> [5240n, 2].
  function decParts(t) {
    const neg = t[0] === "-", u = neg ? t.slice(1) : t, dot = u.indexOf(".");
    const n = BigInt(dot < 0 ? u : u.slice(0, dot) + u.slice(dot + 1));
    return [neg ? -n : n, dot < 0 ? 0 : u.length - dot - 1];
  }
  // A weight in grams as [n, places] (n / 10^places g), or null when its
  // text is not a decimal or its units are not g.
  function grams(value, units) {
    if (typeof value !== "string" || !DEC_RE.test(value) || units !== "g") return null;
    return decParts(value);
  }
  // The sign of 100 * w / b - pct, for a baseline b more than 0.
  function cmpPercent(w, b, pct) {
    const lhs = 100n * w[0] * pow10(b[1]), rhs = pct * b[0] * pow10(w[1]);
    return lhs < rhs ? -1 : lhs > rhs ? 1 : 0;
  }
  const bandOf = (below80, below85) => (below80 ? "critical" : below85 ? "low" : "ok");
  // 100 * w / b as text, rounded half away from zero to one decimal, or to
  // as many more as it takes to be on the same side of 80 and 85 as the
  // exact value: 84.96 is shown 84.96, never 85.0 beside "below 85%".
  function percentText(w, b, band) {
    const den = b[0] * pow10(w[1]);
    for (let k = 1; ; k++) {
      const num = 100n * w[0] * pow10(b[1]) * pow10(k);
      const mag = ((num < 0n ? -num : num) * 2n + den) / (2n * den);
      const q = num < 0n ? -mag : mag, unit = pow10(k);
      if (bandOf(q <= WEIGHT_CRITICAL * unit, q < WEIGHT_LOW * unit) === band || k >= 30) {
        const digits = mag.toString().padStart(k + 1, "0");
        return (q < 0n ? "-" : "") + digits.slice(0, -k) + "." + digits.slice(-k);
      }
    }
  }
  // How a weight stands against the baseline B (a variable_current row, or
  // null): {band: "critical" | "low" | "ok", pct, unitless} when they can be
  // compared, else {why}. A baseline without units is taken as grams
  // (unitless: true, for the page to say so).
  function weightAgainst(value, units, b) {
    if (!b) return { why: "no baseline weight to compare with" };
    // a variable that holds text is not compared, whatever its text (the clients'
    // husbandry grid takes only a baseline stored as a number)
    if (b.value_type !== "number") return { why: `the baseline weight ${b.value} is stored as text, not as a number` };
    const unitless = b.units == null || b.units === "";
    const bUnits = unitless ? "g" : b.units;
    const bg = grams(b.value, bUnits);
    if (!bg) return { why: bUnits === "g" ? `the baseline weight ${b.value} is not a number` : `the baseline weight is in ${b.units}, not in g` };
    if (bg[0] <= 0n) return { why: "the baseline weight is not more than 0" };
    const w = grams(value, units);
    if (!w) return { why: units === "g" ? `${value} is not a number` : `the weight is ${units ? "in " + units : "without units"}, not in g` };
    const band = bandOf(cmpPercent(w, bg, WEIGHT_CRITICAL) <= 0, cmpPercent(w, bg, WEIGHT_LOW) < 0);
    return { band, pct: percentText(w, bg, band), unitless };
  }
  function weightSource(r) { return r.source === "form" ? `${r.form_label || r.form_name}, ${r.session_label}` : "husbandry"; }
  // The subject's latest weight: {value, units, at, state, what}, or null.
  function latestWeight() {
    const sid = S.subject.subject.subject_id, rec = S.subject.latest_weight;
    const cands = [];
    if (rec) cands.push({ value: rec.value, units: rec.units, at: Date.parse(rec.occurred_at), rank: 0, state: "record", what: `${fmtDateTime(rec.occurred_at)}, ${weightSource(rec)}` });
    let corrected = false;
    for (const it of OB.items || []) {
      const w = it.kind === "entry" && it.state === "waiting" && it.summary && it.summary.subject_id === sid ? it.summary.weight : null;
      if (!w) continue;
      if (rec && it.payload.supersedes === String(rec.event_id)) corrected = true;
      cands.push({ value: w.value, units: w.units, at: Date.parse(it.payload.occurred_at), rank: 1, state: "unsent", what: `${fmtDateTime(it.payload.occurred_at)}, ${it.summary.form}, ${it.summary.session_label}` });
    }
    const t = S.typedWeight && S.typedWeight.subject_id === sid && !$("entry-panel").hidden ? S.typedWeight.read() : null;
    if (t) {
      if (rec && t.supersedes === String(rec.event_id)) corrected = true;
      cands.push({ value: t.value, units: t.units, at: t.at, rank: 2, state: "typed", what: fmtDateTime(new Date(t.at)) });
    }
    const live = cands.filter((c) => !(corrected && c.state === "record"));
    live.sort((a, b) => b.at - a.at || b.rank - a.rank);
    return live[0] || null;
  }
  // Colour the subject's card, and say why, from latestWeight().
  function paintWeight() {
    const card = $("subject-card"), line = $("weight-line");
    if (!card || !line || !S.subject) return;
    const w = latestWeight();
    const b = S.subject.baseline && S.subject.baseline.current;
    const cmp = w ? weightAgainst(w.value, w.units, b) : null;
    card.classList.toggle("weight-low", !!cmp && cmp.band === "low");
    card.classList.toggle("weight-critical", !!cmp && cmp.band === "critical");
    clear(line);
    const u = S.subject.weight_unmarked, old = $("weight-unmarked");
    if (old) old.remove();
    if (u && (!w || Date.parse(u.occurred_at) > w.at)) line.after(el("div", { class: "alert", id: "weight-unmarked", text: `The entry of ${fmtDateTime(u.occurred_at)} on ${u.form_label} is later${w ? " than this weight" : ""}, and version ${u.form_version} of that form has no body-weight field: a weight entered on it is not compared with the baseline.` }));
    if (!w) { line.appendChild(el("span", { class: "muted", text: "Latest weight" })); line.appendChild(el("span", { text: "none recorded" })); return; }
    line.appendChild(el("span", { class: "muted", text: { record: "Latest weight", unsent: "Latest weight (not sent yet)", typed: "Weight being entered (not saved)" }[w.state] }));
    line.appendChild(el("strong", { text: withUnits(w.value, w.units) }));
    line.appendChild(el("span", { class: "small muted", text: w.what }));
    if (cmp.why) { line.appendChild(el("span", { class: "small muted", text: `· not compared: ${cmp.why}` })); return; }
    line.appendChild(el("span", { text: `${cmp.pct}% of baseline` }));
    if (cmp.band !== "ok") line.appendChild(helpLink("forms.weight", null, "Help: the colours"));
    if (cmp.unitless) line.appendChild(el("span", { class: "small muted", text: "(the baseline has no units: taken as g)" }));
    if (cmp.band === "critical") line.appendChild(el("span", { class: "chip weight-critical", text: `${WEIGHT_CRITICAL}% of baseline or lower` }));
    else if (cmp.band === "low") line.appendChild(el("span", { class: "chip weight-low", text: `below ${WEIGHT_LOW}% of baseline` }));
  }

  // ----------------------------------------------------- the entry form
  // Only the latest selection is shown (and none made before the latest
  // pickSubject's answer): a later-arriving answer to an earlier one is dropped.
  let sfSeq = 0;
  // AFTERSAVE: the page draws the form again by itself, after a save: the
  // focus then stays where the person has put it since (renderEntry).
  // LEFT: leaveForm's answer, when the caller has asked already.
  async function selectSubjectForm(id, afterSave, left) {
    left = await leaveForm(left);
    if (!left) return;
    const my = ++sfSeq;
    // Typed on in the form shown while this one was read, and kept.
    const stay = () => {
      S.sfId = String(S.inst.ctx.subject_form.subject_form_id);
      if (S.subject) lsSet("caraslab-forms-sf:" + S.subject.subject.subject_id, S.sfId);
      renderSubject();
    };
    S.sfId = id;
    if (S.subject) lsSet("caraslab-forms-sf:" + S.subject.subject.subject_id, id);
    renderSubject();
    try {
      const r = await readThrough("api/context" + q({ subject_form: id }), "context:" + id);
      if (my !== sfSeq) return;
      if (!(await leaveForm(left))) { stay(); return; }
      if (my !== sfSeq) return;
      // a kept copy older than what is shown does not replace it
      if (!(r.kept && S.ctx && String(S.ctx.subject_form.subject_form_id) === id && S.ctxAt > r.at)) { S.ctx = r.data; S.ctxAt = r.at; S.ctxKept = r.kept; }
      if (!r.kept && S.subject && S.subject.subject.subject_id === S.ctx.subject.subject_id) S.subject.latest_weight = S.ctx.latest_weight;
    } catch (e) {
      if (my !== sfSeq) return;
      if (!(await leaveForm(left))) { stay(); return; }
      if (my !== sfSeq) return;
      if (!(e instanceof NetError)) toast(e.message, "error");
      if (!S.ctx || String(S.ctx.subject_form.subject_form_id) !== id) {
        if (e instanceof NetError) {
          const p = clear($("entry-panel"));
          S.inst = null; S.typedWeight = null;
          p.hidden = false; $("plot-panel").hidden = true; $("history-panel").hidden = true;
          p.appendChild(el("div", { class: "card" }, el("p", { class: "alert", text: "The server cannot be reached, and this form has not been opened in this browser while it could be, so it cannot be filled in offline." })));
          paintOffline();
        }
        return;
      }
    }
    newEntry(afterSave);
    renderPlotPanel();
    paintOffline();
    await loadHistory();
  }

  function headerValue(item) {
    const c = S.ctx, s = c.subject, sf = c.subject_form;
    const occurred = currentOccurredDate();
    if (item.variable) {
      let v = null;
      if (item.source === "subject") v = c.subject_variables[item.variable];
      else if (item.source === "project") v = c.project_variables[item.variable];
      else if (item.source === "previous_entry" && c.previous_entry) {
        const pv = item.variable === "entry note" ? c.previous_entry.note : c.previous_entry.field_values[item.variable];
        if (pv != null) v = { value: pv, units: (c.form.variables[item.variable] || {}).units, set_at: c.previous_entry.occurred_at };
      }
      const def = c.form.variables[item.variable] || {};
      const label = item.label || def.label || item.variable;
      const where = item.source === "previous_entry" ? " (previous entry)" : item.source === "project" ? " (project)" : "";
      return [label + where, v ? `${v.value}${v.units ? " " + v.units : ""}` : "not set", v && v.set_at ? fmtDate(v.set_at) : null];
    }
    switch (item.item) {
      case "project": return ["Project", sf.project + (String(sf.project_id) !== String(s.project_id) ? ` (subject's own: ${s.project})` : ""), sf.project_description || null];
      case "members": return ["Project members", c.members.map((m) => m.full_name + (m.role ? ` (${m.role})` : "")).join(", ") || "none listed"];
      case "species": return ["Species", s.species || s.species_code || "—"];
      case "sex": return ["Sex", { F: "Female", M: "Male", U: "Unknown" }[s.sex] || s.sex];
      case "strain": return ["Strain", s.strain || "—"];
      case "genotype": return ["Genotype", s.genotype || "—"];
      case "date_of_birth": return ["Date of birth", s.date_of_birth || "unknown"];
      case "age": {
        const born = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s.date_of_birth || "");
        if (!born || !occurred) return ["Age at the session", "unknown"];
        // calendar days, from the date of birth to the session's date in the
        // browser's zone: counted on UTC midnights, so that a day of 23 or 25
        // hours (a daylight-saving change) is still one day
        const days = (Date.UTC(occurred.getFullYear(), occurred.getMonth(), occurred.getDate())
          - Date.UTC(Number(born[1]), Number(born[2]) - 1, Number(born[3]))) / 86400000;
        return ["Age at the session", `${days} days (${(days / 7).toFixed(1)} weeks)`];
      }
      case "source": return ["Source", s.source || "—"];
      case "subject_notes": return ["Subject notes", s.notes || "—"];
      case "tags": return ["Subject tags", c.subject_tags.join(", ") || "none"];
      case "latest_weight": {
        const w = c.latest_weight;
        if (!w) return ["Latest weight", "none recorded"];
        const b = c.subject_variables[BASELINE];
        const cmp = weightAgainst(w.value, w.units, b);
        return ["Latest weight", withUnits(w.value, w.units) + (cmp.pct ? ` · ${cmp.pct}% of baseline ${cmp.unitless ? b.value + " (no units: taken as g)" : withUnits(b.value, b.units)}` : ""), `${fmtDateTime(w.occurred_at)}, ${weightSource(w)}` + (c.weight_unmarked && Date.parse(c.weight_unmarked.occurred_at) > Date.parse(w.occurred_at) ? `. The entry of ${fmtDateTime(c.weight_unmarked.occurred_at)} is later; its version of ${c.weight_unmarked.form_label} (${c.weight_unmarked.form_version}) has no body-weight field.` : "")];
      }
      case "endpoint": return ["Endpoint", s.is_endpointed ? "endpointed " + fmtDateTime(s.endpoint_at) : "none"];
      case "last_surgery": {
        const g = c.last_surgery;
        if (!g) return ["Last surgery", "none recorded"];
        return ["Last surgery", [g.procedure, g.target_region, g.hemisphere].filter(Boolean).join(" · ") || "surgery", fmtDateTime(g.occurred_at)];
      }
      case "last_entry": {
        const pe = c.previous_entry;
        return ["Previous entry on this form", pe ? `${pe.session_label}` : "none", pe ? fmtDateTime(pe.occurred_at) : null];
      }
      default: return [item.item, "—"];
    }
  }

  function currentOccurredDate() {
    const inp = $("f-occurred");
    if (inp && inp.value) {
      // as the page put it; typed: when it happens (twice: the one chosen, else the first)
      const k = occurredTyped(inp), d = k ? occurredChosen(inp) || k.at[0] : occurredAsPut(inp) ? new Date(inp.dataset.stored) : null;
      if (d && !isNaN(d)) return d;
    }
    return new Date();
  }
  // The session time's input still shows what the page put there.
  function occurredAsPut(inp) { return !!inp.value && !!inp.dataset.stored && inp.value === inp.dataset.shown; }
  // The session time's input holds a time the person typed (not the one the
  // page put there): how often it happens on its date (localTimeKind), else
  // null.
  function occurredTyped(inp) {
    return inp.value && !occurredAsPut(inp) ? localTimeKind(inp.value) : null;
  }
  // Of such a time that happens twice, the one the person chose (dataset.fold,
  // set by the question beside the input and cleared when the time is
  // changed), or null.
  function occurredChosen(inp) {
    const k = occurredTyped(inp);
    return k && k.kind === "twice" && inp.dataset.fold ? k.at[inp.dataset.fold === "second" ? 1 : 0] : null;
  }
  // Under a date-and-time input, in BOX: the question which of the two a
  // typed time that happens twice on its date is (K, its localTimeKind).
  // Neither is chosen for the person; CHOOSE is called with "first" or
  // "second". For any other K the box is left empty.
  function askWhichOfTwo(box, localValue, k, name, question, choose) {
    clear(box);
    if (!k || k.kind !== "twice") return;
    const hhmm = localValue.slice(11, 16);
    box.appendChild(el("div", { text: `${hhmm} happens twice on ${localValue.slice(0, 10)}: the clocks go back. ${question}` }));
    box.appendChild(el("div", { class: "choices", role: "radiogroup", "aria-label": `Which ${hhmm}` }, ["first", "second"].map((w, i) => {
      const r = el("input", { type: "radio", name, value: w });
      r.addEventListener("change", () => choose(w));
      return el("label", null, r, `the ${w} ${hhmm}, ${offsetLabel(k.at[i])}`);
    })));
  }
  // What is said beside a date-and-time input of a typed time that never
  // happens on its date. It is refused, never moved to a time that does.
  function neverHappens(localValue) {
    return `${localValue.slice(11, 16)} does not happen on ${localValue.slice(0, 10)}: the clocks go forward and skip it. Change the time.`;
  }
  // "UTC-04:00 (EDT)": what tells the two apart.
  function offsetLabel(d) {
    const off = -d.getTimezoneOffset(), a = Math.abs(off);
    let name = "";
    try { name = (new Intl.DateTimeFormat("en-US", { timeZoneName: "short" }).formatToParts(d).find((x) => x.type === "timeZoneName") || {}).value || ""; } catch (e) { /* the offset alone */ }
    const utc = `UTC${off >= 0 ? "+" : "-"}${pad2(Math.floor(a / 60))}:${pad2(a % 60)}`;
    return name && !/^(GMT|UTC)/.test(name) ? `${utc} (${name})` : utc;
  }
  // The session time to send, from the input INP. While the input still
  // shows what the page put there, it is the instant the page has for it
  // (dataset.stored): in a correction the entry's time as the server gave it
  // (not moved to the minute), in a new entry the minute the form was opened
  // at. Neither is read back from the local text, which in the hour repeated
  // when the clocks go back names two instants (an entry made at the second
  // 01:30 would be stored at the first, an hour early). Otherwise it is the
  // minute in the input, in UTC, and for a time that happens twice the one
  // the person chose. INP's value must be a date and time that happens, and
  // of one that happens twice one must have been chosen (saveEntry checks
  // all three first).
  function occurredText(inp) {
    if (occurredAsPut(inp)) return inp.dataset.stored;
    return (occurredChosen(inp) || localTimeKind(inp.value).at[0]).toISOString();
  }

  function renderHeaderCard(def) {
    const grid = el("div", { class: "header-card" });
    const items = def.header && def.header.length ? def.header : DEFAULT_HEADER;
    for (const item of items) {
      const [k, v, sub] = headerValue(item);
      grid.appendChild(el("div", { class: "header-item" }, el("div", { class: "k", text: k }), el("div", { class: "v", text: v }), sub ? el("div", { class: "small muted", text: sub }) : null));
    }
    return grid;
  }

  function fieldsOf(def) {
    const out = [];
    for (const sec of def.sections || []) for (const f of sec.fields || []) if (DATA_WIDGETS.includes(f.widget)) out.push(f);
    return out;
  }

  // ---------------------------------------------------------- layout
  // The fields of a section are laid out in a grid of columns
  // (forms.css, .fields), in the template's order, row by row; never
  // reordered to fill gaps. How many columns a field takes follows from
  // what it is: a number, whole number, date, time, date and time or yes/no
  // one; one-line text two; several-line text the whole row; a choice as
  // many as its options need. A long label widens a one-column field. Where
  // there is room for one column only, every field takes the whole row.
  const usesList = (f) => f.widget === "choice" && (f.options || []).length > 5;
  const optionText = (o) => o.label || o.value || "";
  function fieldSpan(f, labelText) {
    if (f.widget === "longtext") return "full";
    let span = 1;
    if (f.widget === "text") span = 2;
    else if (usesList(f)) span = Math.max(...f.options.map((o) => optionText(o).length)) > 28 ? 2 : 1;
    else if (f.widget === "choice") {
      // a radio button and the gaps around it take about five characters
      const chars = (f.options || []).reduce((n, o) => n + optionText(o).length + 5, 0);
      span = chars <= 30 ? 1 : chars <= 64 ? 2 : "full";
    }
    if (span === 1 && labelText.length > 32) span = 2;
    return span;
  }
  // One field of a .fields grid: its label, its control, and the lines
  // under it (help, previous value, message). They are always three, the
  // three rows of the grid the field occupies, so that labels and controls
  // line up across a row.
  function fieldBox(span, labelNode, control, ...below) {
    return el("div", { class: `field span-${span}` }, labelNode, control, el("div", { class: "fbelow" }, ...below));
  }

  // A message that appears when a field is left can make its row taller
  // and move the fields under it. When the field is left by pressing on
  // another control, the message waits until the press is over (and its
  // click has landed), so the control never moves away under the pointer.
  const afterPress = { down: false, queue: [] };
  function runAfterPress() { afterPress.queue.splice(0).forEach((fn) => fn()); }
  function pressOver() { afterPress.down = false; setTimeout(runAfterPress, 0); }
  document.addEventListener("pointerdown", () => { afterPress.down = true; }, true);
  document.addEventListener("pointerup", pressOver, true);
  document.addEventListener("pointercancel", pressOver, true);
  function whenPressOver(fn) {
    if (!afterPress.down) { fn(); return; }
    afterPress.queue.push(fn);
    setTimeout(runAfterPress, 1500); // a press whose release is never seen
  }

  // Build one field's input. Returns {input, get(), set(v), units}
  function fieldControl(f, idBase, variables) {
    const def = variables[f.variable] || {};
    const units = f.units || def.units;
    let input, get, set, problem = null, below = null;
    if (f.widget === "number" || f.widget === "integer") {
      input = el("input", { type: "text", id: idBase, inputmode: f.widget === "integer" ? "numeric" : "decimal", autocomplete: "off", spellcheck: "false" });
      get = () => input.value.trim(); set = (v) => { input.value = v || ""; };
    } else if (f.widget === "text") {
      input = el("input", { type: "text", id: idBase, autocomplete: "off" });
      get = () => input.value; set = (v) => { input.value = v || ""; };
    } else if (f.widget === "longtext") {
      input = el("textarea", { id: idBase, rows: 3 });
      get = () => input.value; set = (v) => { input.value = v || ""; };
    } else if (f.widget === "date" || f.widget === "time") {
      input = el("input", { type: f.widget, id: idBase });
      get = () => input.value; set = (v) => { input.value = v || ""; };
    } else if (f.widget === "datetime") {
      input = el("input", { type: "datetime-local", id: idBase });
      // A value set here (a correction's) is given back as the text stored
      // while the input still shows it as it was set: only a value changed
      // is written from the input (to the minute, in this browser's zone).
      // A time typed here that happens twice on its date (the clocks go
      // back) is asked about under the field (below), and one that never
      // happens (they go forward) is refused: problem() says so, and until
      // the person has chosen or changed it get() gives the text without an
      // offset, which is not a value (valueProblem; the database's rule).
      let stored = null, shownAs = null, fold = null;
      const asSet = () => stored !== null && input.value === shownAs;
      const typed = () => (input.value && !asSet() ? localTimeKind(input.value) : null);
      below = el("div", { class: "msg warn", id: idBase + "-twice", hidden: true });
      const ask = () => {
        fold = null;
        // once chosen, the field is looked at again as when it is left
        askWhichOfTwo(below, input.value, typed(), idBase + "-fold", "Which one is meant?", (w) => { fold = w; input.dispatchEvent(new Event("change")); });
        below.hidden = !below.firstChild;
      };
      input.addEventListener("input", ask);
      get = () => {
        if (asSet()) return stored;
        const k = typed();
        const at = !k ? null : k.kind === "twice" ? (fold ? k.at[fold === "second" ? 1 : 0] : null) : k.at[0];
        return at ? withOffset(input.value, at) : input.value;
      };
      // Why the time typed cannot be saved as it is: a sentence; "" for a
      // time that happens twice while the form is not being saved (the
      // question under the field says it); null when it is neither.
      // A year so far off that no offset brings the time into range is said
      // first: how a clock here stood then (localTimeKind) says nothing.
      problem = (saving) => {
        const k = typed(), utc = k ? Date.parse(input.value.slice(0, 16) + "Z") : NaN;
        if (utc < TIME_MIN - 86400000 || utc > TIME_END + 86400000) return rangeProblem(input.value);
        if (k && k.kind === "never") return neverHappens(input.value);
        if (k && k.kind === "twice" && !fold) return saving ? `${input.value.slice(11, 16)} happens twice on ${input.value.slice(0, 10)}: choose the first or the second, under the field.` : "";
        return null;
      };
      set = (v) => { const d = v ? new Date(v) : null; input.value = d && !isNaN(d) ? localInputValue(d) : ""; stored = input.value ? v : null; shownAs = input.value; ask(); };
    } else if (usesList(f)) {
      input = el("select", { id: idBase }, el("option", { value: "", text: "—" }), ...(f.options || []).map((o) => el("option", { value: o.value, text: o.label || o.value })));
      get = () => input.value; set = (v) => { input.value = v || ""; };
    } else { // choice with few options, or yes/no: radio buttons, one click
      const opts = f.widget === "yesno" ? [{ value: "yes", label: "Yes" }, { value: "no", label: "No" }] : (f.options || []);
      input = el("div", { class: "choices", id: idBase, role: "radiogroup" });
      const name = idBase + "-r";
      for (const o of opts) {
        const r = el("input", { type: "radio", name, value: o.value });
        // a second click on the chosen option clears an optional field
        r.addEventListener("click", () => { if (r.dataset.was === "1" && !f.required) { r.checked = false; r.dispatchEvent(new Event("input", { bubbles: true })); } r.dataset.was = r.checked ? "1" : "0"; [...input.querySelectorAll("input")].forEach((x) => { if (x !== r) x.dataset.was = "0"; }); });
        input.appendChild(el("label", null, r, o.label || o.value));
      }
      get = () => { const c = input.querySelector("input:checked"); return c ? c.value : ""; };
      set = (v) => { for (const r of input.querySelectorAll("input")) { r.checked = r.value === v; r.dataset.was = r.checked ? "1" : "0"; } };
    }
    return { input, get, set, units, problem, below };
  }

  // Whether the form on the screen holds something typed or chosen that is
  // nowhere else: not saved, and not in the outbox (a save puts it there
  // before it is sent, and an entry the database refuses stays there).
  function formUnsaved() { return !!S.inst && S.inst.edited; }
  // The two places where a person's work is before it is saved: the entry
  // form and the template builder. on: what is there now; edits: a value that
  // changes with every edit of it; words: what would be lost.
  const WORK = {
    form: { unsaved: formUnsaved, on: () => S.inst, edits: () => S.inst.edits, stay: "Stay on the form", words: () => {
      const { ed, ctx: c } = S.inst;
      return `The ${ed.mode === "correct" ? `correction of ${ed.entry.session_label}` : "entry"} on ${c.subject_form.form_label} of ${c.subject.subject_id} has not been saved.${ed.from ? " The refused entry it goes on from stays on the Unsent tab." : ""}`;
    } },
    builder: { unsaved: builderUnsaved, on: () => S.builder, edits: () => builderText(S.builder), stay: "Stay on the template",
      words: () => `The template ${S.builder.label.trim() || S.builder.name.trim() || "being built"} has changes that are not published.` },
  };
  const EVERY_WORK = Object.keys(WORK);
  // Asked before anything takes the form off the screen (another subject or
  // subject form, a correction, Clear, ...: leaveForm), empties the builder
  // (Close, another template: leaveBuilder) or both (signing out). Every such
  // way calls this first, and goes on only with an answer that is not null.
  // With nothing unsaved in WHICH it asks nothing. The answer stands for them
  // as they are now: a caller that reads from the server before it draws
  // passes it back as BEFORE, and is asked again only when something was
  // typed meanwhile. WHY says what would take them away when that is not
  // plain. Changing the tab takes nothing away: both stay as they are.
  async function leave(which, before, why) {
    const at = {};
    for (const w of which) at[w] = { on: WORK[w].on(), edits: WORK[w].unsaved() ? WORK[w].edits() : null };
    const open = which.filter((w) => at[w].edits !== null);
    if (!open.length || (before && open.every((w) => before[w].on === at[w].on && before[w].edits === at[w].edits))) return at;
    if ($("dialog").open) { toast("What you typed has not been saved, so it was left as it is.", "warn"); return null; }
    const go = await openDialog((d, done) => {
      d.appendChild(el("h2", { text: "Discard what you typed?" }));
      d.appendChild(el("p", { text: [...open.map((w) => WORK[w].words()), why, "What you typed or chose there is lost if you go on."].filter(Boolean).join(" ") }));
      const stay = el("button", { type: "button", class: "primary", text: open.length > 1 ? "Stay" : WORK[open[0]].stay, onclick: () => done(false) });
      d.appendChild(el("div", { class: "actions" }, stay, el("button", { type: "button", class: "danger", text: "Discard it", onclick: () => done(true) }), el("span", { class: "small muted", text: "Esc stays" })));
    }, "forms.enter.leave"); // (the dialog gives the focus to its first button: stay)
    if (go !== true) return null;
    return which.every((w) => WORK[w].on() === at[w].on) ? at : leave(which, null, why);
  }
  const leaveForm = (before, why) => leave(["form"], before, why);
  const leaveBuilder = (before, why) => leave(["builder"], before, why);
  // FN draws the form again, empty, if it may be left.
  async function leaveAnd(fn) { if (await leaveForm()) fn(); }

  // An empty form for a new entry on the subject form shown (S.ctx).
  function newEntry(afterSave) {
    S.edit = { mode: "new", entry: null, bundle: S.ctx.form };
    renderEntry(afterSave);
  }

  // Draw the form for S.edit. Each drawing is an instance of its own
  // (S.inst), with the event id its entry is sent under, minted here and
  // never at a press of Save: however often one form is saved, it is one
  // entry (forms.md §7). What a save finds when its answer arrives is
  // judged by the instance: only the form it saved is redrawn or cleared.
  //   id, ctx, ed   the entry's id, the context and the edit it was drawn for
  //   saving        from the press of Save until the form is drawn again or
  //                 the save has failed in a way that leaves it to the person
  //   touched       something was typed or chosen in it
  //   edited        ... that is nowhere else: since it was drawn, or since a
  //                 save put it in the outbox (formUnsaved, leaveForm)
  //   edits         how often something was
  function renderEntry(afterSave) {
    const p = clear($("entry-panel"));
    p.hidden = false;
    const c = S.ctx, sf = c.subject_form, ed = S.edit, bundle = ed.bundle, def = bundle.definition;
    const card = el("div", { class: "card" });
    const inst = { id: uuid(), ctx: c, ed, saving: false, touched: false, edited: false, edits: 0 };
    S.inst = inst;
    const touch = () => { inst.touched = inst.edited = true; inst.edits++; };
    card.addEventListener("input", touch);
    // going on from a refused entry (continueEntry): what it holds is filled in
    const from = ed.from || null, given = from ? from.payload : null, leftOver = [];
    if (from) { inst.touched = inst.edited = true; inst.edits = 1; }
    const title = ed.mode === "correct" ? `Correct the entry of ${ed.entry.session_label}` : `${sf.form_label}`;
    card.appendChild(helpLink(ed.mode === "correct" ? "forms.correct" : "forms.enter.fields", "card-help"));
    card.appendChild(el("div", { class: "row between gap" },
      el("h2", null, badgeImg(sf.project_badge, sf.project, "lg"), title),
      el("span", { class: "muted small", text: `${sf.form_name} · version ${bundle.version} · project ${sf.project}` })));
    const lockedMsg = el("div", { class: "alert error", id: "form-locked", hidden: true });
    card.appendChild(lockedMsg);
    inst.sayLocked = () => {
      const held = [[sf.project, sf.project_lock], [c.subject.project, c.subject.project_lock]].find(([, lock]) => lock);
      lockedMsg.hidden = !held;
      clear(lockedMsg);
      if (held) lockedMsg.append(lockIcon(held[1]), `The project ${held[0]} is locked: no entry can be saved, corrected or withdrawn here until the lock is removed. ${sentence(lockText(held[1]))}`);
    };
    inst.sayLocked();
    // The subject's form has been moved to version V while this form was open
    // (versionMoved); null: it has not, or not any more.
    const movedMsg = el("div", { class: "alert", id: "form-moved", hidden: true });
    card.appendChild(movedMsg);
    inst.sayMoved = (v) => { movedMsg.hidden = !v; movedMsg.textContent = v ? `The subject's form uses version ${v} by now, and this form is version ${bundle.version}. You can go on: when you save, you choose whether the entry goes on as version ${v} or is saved as version ${bundle.version}.` : ""; };
    const fromBox = card.appendChild(el("div", { id: "continued", hidden: !from }));
    if (S.ctxKept) card.appendChild(el("div", { class: "alert", text: `Offline: this form is as read in this browser at ${fmtDateTime(new Date(S.ctxAt))}. Its version of the template, the top of the form and the previous entry are as they were then. The database checks the entry again when it is sent; if the subject's form has moved to another version of the template since, it is not stored until you have chosen which version to save it on.` }));
    if (c.subject.is_endpointed) card.appendChild(el("div", { class: "alert error", text: "This subject has an endpoint event. Check the animal before entering data." }));
    if (sf.form_description) card.appendChild(el("p", { class: "muted", text: sf.form_description }));
    card.appendChild(renderHeaderCard(def));
    if (c.csv && c.csv.status) card.appendChild(el("div", { class: "alert" }, `This subject's CSV file is waiting to be rewritten (${c.csv.message || c.csv.status}). `, helpLink("forms.csv", null, "Help: the CSV files")));

    // session date/time and label
    const occurred = el("input", { type: "datetime-local", id: "f-occurred", required: true });
    const label = el("input", { type: "text", id: "f-label", required: true, autocomplete: "off" });
    let labelEdited = false;
    const now = ed.mode === "correct" ? new Date(ed.entry.occurred_at) : given ? new Date(given.occurred_at) : new Date();
    occurred.value = localInputValue(now);
    // Unless the time is changed here, a correction sends the entry's time as
    // the server gave it, and a new entry the minute it was opened at, as
    // the instant it is (occurredText).
    if (!isNaN(now)) { occurred.dataset.stored = ed.mode === "correct" ? ed.entry.occurred_at : given ? given.occurred_at : new Date(Math.floor(now.getTime() / 60000) * 60000).toISOString(); occurred.dataset.shown = occurred.value; }
    // A time typed here that happens twice on its date (the clocks go back):
    // said, and asked, never guessed. One that never happens (the clocks go
    // forward): said, and refused, never moved.
    const foldBox = el("div", { class: "msg warn", id: "f-occurred-twice" });
    const neverMsg = el("div", { class: "msg", id: "f-occurred-never" });
    // A time the database does not take (rangeProblem, by its instant): said
    // as a field's is, on leaving the box and at Save, also when a correction
    // has not changed it. Returns why, or null.
    const rangeMsg = el("div", { class: "msg", id: "f-occurred-range" });
    inst.sayRange = () => {
      const k = occurredTyped(occurred);
      let why = null;
      if (occurred.value && !(k && k.kind !== "once" && !occurredChosen(occurred))) why = rangeProblem(k || occurredAsPut(occurred) ? occurredText(occurred) : occurred.value);
      rangeMsg.textContent = why ? "The session time " + why : "";
      if (why) markInvalid(occurred, true);
      return why;
    };
    const askFold = () => {
      delete occurred.dataset.fold;
      rangeMsg.textContent = "";
      const k = occurredTyped(occurred), never = !!k && k.kind === "never";
      askWhichOfTwo(foldBox, occurred.value, k, "f-occurred-fold", "Which one was the session at?", (w) => { occurred.dataset.fold = w; markInvalid(occurred, false); refreshHeader(); });
      neverMsg.textContent = never ? neverHappens(occurred.value) : "";
      markInvalid(occurred, never);
    };
    label.value = ed.mode === "correct" ? ed.entry.session_label : given ? given.session_label : defaultLabel(occurred.value);
    labelEdited = ed.mode === "correct" || !!given;
    const dupMsg = el("div", { class: "msg warn" }), labelMsg = el("div", { class: "msg" });
    const checkDup = () => {
      const v = label.value.trim();
      const dup = v && c.labels.includes(v) && !(ed.mode === "correct" && ed.entry.session_label === v);
      dupMsg.textContent = dup ? "This subject form already has an entry with this session label." : "";
      const problem = formulaProblem(label.value);
      labelMsg.textContent = problem ? "The label " + problem : "";
      markInvalid(label, !!problem);
    };
    occurred.addEventListener("input", () => { if (!labelEdited) label.value = defaultLabel(occurred.value); checkDup(); askFold(); refreshHeader(); });
    for (const ev of ["change", "blur"]) occurred.addEventListener(ev, () => whenPressOver(inst.sayRange));
    label.addEventListener("input", () => { labelEdited = true; checkDup(); });
    checkDup();
    card.appendChild(el("div", { class: "fields form-section" },
      fieldBox(2, el("label", { class: "flabel", for: "f-occurred", text: "Session date and time" }), occurred, el("div", { class: "help" }, ZONE ? "In your time zone, " + ZONE + ". " : "In your time zone. ", helpLink("forms.enter.time")), foldBox, neverMsg, rangeMsg),
      fieldBox(2, el("label", { class: "flabel", for: "f-label", text: "Session label" }), label, el("div", { class: "help", text: "Free text; follows the date and time until you change it." }), dupMsg, labelMsg)));

    // the fields, one grid per section
    const controls = [];
    const prev = c.previous_entry && c.previous_entry.form_name === sf.form_name ? c.previous_entry : null;
    let n = 0;
    // One field in GRID. LATER: the version that added it, for a field that a
    // correction can fill in though its entry's version does not have it.
    const addField = (f, grid, later) => {
      const id = "f-" + (n++);
      const ctl = fieldControl(f, id, bundle.variables);
      const vdef = bundle.variables[f.variable] || {};
      const msg = el("div", { class: "msg" });
      const text = (f.label || vdef.label || f.variable) + (ctl.units ? ` (${ctl.units})` : "");
      const group = ctl.input.tagName === "DIV", required = f.required && !later;
      if (group) ctl.input.setAttribute("aria-labelledby", id + "-l");
      const wrap = fieldBox(fieldSpan(f, text),
        el(group ? "span" : "label", { class: "flabel", for: group ? null : id, id: group ? id + "-l" : null },
          text, required ? el("span", { class: "req", text: "*", title: "required" }) : null),
        ctl.input,
        helpLine(f.help),
        f.show_previous && prev && prev.field_values[f.variable] != null ? el("div", { class: "prev", text: `Previous: ${prev.field_values[f.variable]}${ctl.units ? " " + ctl.units : ""} (${prev.session_label})` }) : null,
        ctl.below, msg);
      if (ed.mode === "correct") ctl.set(ed.entry.field_values[f.variable]);
      const check = () => {
        const v = ctl.get(), own = ctl.problem ? ctl.problem(false) : null;
        msg.textContent = own !== null ? own : v && v.trim() ? (valueProblem(f, v) || "") : "";
        markInvalid(ctl.input, !!msg.textContent);
      };
      const onChange = () => whenPressOver(check);
      ctl.input.addEventListener("change", onChange);
      ctl.input.addEventListener("blur", onChange, true);
      controls.push({ f, ctl, msg, later });
      grid.appendChild(wrap);
    };
    for (const sec of def.sections || []) {
      const grid = el("div", { class: "fields" });
      card.appendChild(el("section", { class: "form-section" }, sec.title ? el("h3", { text: sec.title }) : null, grid));
      for (const f of sec.fields || []) {
        if (f.widget === "heading") { grid.appendChild(headingLine(f.text)); continue; }
        if (f.widget === "instruction") { grid.appendChild(instructionBox(f.text)); continue; }
        addField(f, grid);
      }
    }
    // Fields that a later version of the template added: an old entry was never
    // asked for them. A correction may fill them in; the entry keeps its version.
    const laterFields = ed.mode === "correct" ? bundle.later_fields || [] : [];
    if (laterFields.length) {
      const grid = el("div", { class: "fields" });
      const filled = laterFields.some((r) => ed.entry.field_values[r.variable] != null);
      card.appendChild(el("details", { class: "form-section", id: "later-fields", open: filled },
        el("summary", null, el("h3", { text: `Fields added since version ${bundle.version} (${laterFields.length})` })),
        el("p", { class: "help", text: `This entry was made on version ${bundle.version}, which did not ask for these. Fill in what you know of this session, or leave them empty. The entry stays on version ${bundle.version}, and a value filled in here is marked as added later. ` }, helpLink("forms.correct.later")), grid));
      for (const r of laterFields) addField(r.field, grid, r.form_version);
    }
    // The refused entry's values: each whose variable is still a field here, and
    // that is still a value of it, is filled in; the others are listed, and can
    // be put into the note.
    if (given) {
      for (const [name, v] of Object.entries(given.values)) {
        const c2 = controls.find((x) => x.f.variable === name);
        const why = !c2 ? "is not a field of this version" : valueProblem(c2.f, v);
        if (!why) { c2.ctl.set(v); if (c2.ctl.get() === v) continue; c2.ctl.set(""); }
        const old = (from.labels || {})[name] || name;
        leftOver.push({ text: `${old}: ${v}`, why: why || "cannot be shown in this field" });
      }
    }

    // tags (the form's own, and those chosen from the existing ones) and the note
    const tagBox = el("div", { class: "tag-field" }, el("div", { class: "help", text: "Loading the tags…" }));
    const tagField = { ctl: null };
    buildEntryTags(tagBox, tagField, def.tags || [], ed.mode === "correct" ? ed.entry : null, touch, given ? given.tags : null);
    card.appendChild(helpLink("forms.enter.tags", null, "Help: tags on an entry"));
    const note = el("textarea", { id: "f-note", rows: 3 });
    if (ed.mode === "correct") note.value = ed.entry.note || "";
    if (given) note.value = given.note || "";
    if (from) {
      const was = given.form_version || from.summary.version;
      fromBox.appendChild(el("div", { class: "alert", text: `This goes on from the entry filled in on version ${was}: what version ${bundle.version} still has is filled in below. Check it, fill in what is new, and save. The refused entry stays on the Unsent tab until this one is saved.` }));
      if (leftOver.length) {
        const put = el("button", { type: "button", text: "Add them to the note", onclick: () => { note.value = (note.value.trim() ? note.value.replace(/\s+$/, "") + "\n" : "") + leftOver.map((x) => x.text).join("\n"); put.disabled = true; touch(); } });
        fromBox.appendChild(el("div", { class: "alert", id: "left-over" }, el("div", { text: `Not taken over, because version ${bundle.version} has no place for ${leftOver.length === 1 ? "it" : "them"}:` }),
          el("ul", { class: "changes" }, leftOver.map((x) => el("li", { text: `${x.text} (${x.why})` }))), put));
      }
    }
    card.appendChild(el("div", { class: "fields form-section" },
      fieldBox("full", el("label", { class: "flabel", for: "f-tags", text: "Tags" }), tagBox, el("div", { class: "help", text: "Optional: choose from the existing tags, for example to mark a session with a hardware issue. They can be changed later without correcting the entry." })),
      fieldBox("full", el("label", { class: "flabel", for: "f-note", text: "Note" }), note, el("div", { class: "help", text: "Anything else about this session. It can be changed later without correcting the entry." }))));

    const saveBtn = el("button", { type: "button", class: "primary", text: ed.mode === "correct" ? "Save correction (Ctrl+S)" : "Save (Ctrl+S)" });
    const status = el("span", { class: "small muted" });
    const save = () => saveEntry(inst, controls, occurred, label, note, status, tagField);
    saveBtn.addEventListener("click", save);
    const choice = card.appendChild(el("div", { id: "version-choice", hidden: true }));
    card.appendChild(el("div", { class: "actions entry-actions" }, saveBtn,
      ed.mode === "correct" ? el("button", { type: "button", onclick: () => leaveAnd(newEntry), text: "Cancel correction" }) : el("button", { type: "button", onclick: () => leaveAnd(from ? newEntry : renderEntry), text: "Clear" }),
      status, helpLink("forms.enter.save", null, "Help: saving")));
    p.appendChild(card);
    S.saveEntryAction = () => { if (inst.choosing) { choice.scrollIntoView({ block: "center" }); toast("Choose above which version to save this entry on.", "warn"); } else saveBtn.click(); };
    // The database refused the entry because the subject's form uses another
    // version by now. Saving again as it is would be refused again: the person
    // chooses, with what is on the form now.
    inst.chooseVersion = async (item) => {
      const mine = bundle.version, now = item.moved.form_version;
      inst.choosing = true;
      saveBtn.disabled = true;
      movedMsg.hidden = true;
      status.textContent = "Not saved yet: choose which version to save it on.";
      const list = el("div");
      clear(choice).appendChild(el("div", { class: "alert" }, el("div", { text: `Not saved: this form is version ${mine}, and the subject's form uses version ${now} by now. What you typed is here, and on the Unsent tab.` }), list,
        el("div", { class: "actions" },
          el("button", { type: "button", class: "primary", text: `Continue on version ${now}…`, onclick: () => {
            // as it is on the form now, which may have been changed since it was refused
            const values = {};
            for (const { f, ctl } of controls) { const v = ctl.get(); if (v && v.trim()) values[f.variable] = v; }
            const k = occurredTyped(occurred), good = occurred.value && (occurredAsPut(occurred) || (k && (k.kind === "once" || (k.kind === "twice" && occurredChosen(occurred)))));
            continueEntry(Object.assign({}, item, { payload: Object.assign({}, item.payload, { values, note: note.value.trim() ? note.value : null, session_label: label.value, occurred_at: good ? occurredText(occurred) : item.payload.occurred_at }, tagField.ctl ? { tags: tagField.ctl.get() } : {}) }), inst);
          } }),
          el("button", { type: "button", text: `Save as version ${mine}`, onclick: () => {
            inst.keepVersion = true; inst.choosing = false;
            saveBtn.disabled = false; saveBtn.textContent = `Save as version ${mine} (Ctrl+S)`;
            choice.hidden = true;
            save();
          } })),
        el("div", { class: "small", text: `Continue: the form of version ${now}, filled in with what it still has. Save as version ${mine}: the entry is stored as you filled it in, on version ${mine}. ` }, helpLink("forms.unsent.version"))));
      choice.hidden = false;
      choice.scrollIntoView({ block: "center" });
      try { const rows = await changesBetween(sf.form_name, mine, now); list.appendChild(el("div", { text: `Version ${now} differs from version ${mine}:` })); list.appendChild(changesList(rows, "In nothing.")); } catch (e) { /* the choice stands without it */ }
    };
    // While the entry is on its way nothing in the form can be changed or
    // pressed: what would be typed then would be in no entry.
    let held = [], focused = null;
    inst.busy = (on) => {
      inst.saving = on;
      if (on) {
        focused = card.contains(document.activeElement) ? document.activeElement : null;
        held = [...card.querySelectorAll("input, select, textarea, button")].filter((x) => !x.disabled);
        for (const x of held) x.disabled = true;
      } else {
        for (const x of held) x.disabled = false;
        held = [];
        if (focused && focused.isConnected && document.activeElement === document.body) focused.focus();
      }
    };
    // The reasons the database gave, beside the fields they are about.
    // GONE: the entry it corrects was corrected or withdrawn since, so no
    // save from here can be taken.
    inst.showProblems = (item, gone) => {
      inst.edited = false;
      const problems = item.problems || [];
      for (const { f, ctl, msg } of controls) {
        const x = problems.find((y) => y.field === f.variable);
        if (x) { msg.textContent = x.problem; markInvalid(ctl.input, true); }
      }
      if (tagField.ctl) tagField.ctl.say(problems.filter((x) => x.field === "tags").map((x) => x.problem).join("; "));
      if (item.moved) { inst.chooseVersion(item); return; }
      status.textContent = gone ? "Not saved, and it cannot be: the entry it corrects is no longer in use. What you typed is kept on the Unsent tab." : "Not saved. Correct it here and save again; until then it is also kept on the Unsent tab.";
    };

    function refreshHeader() {
      const old = card.querySelector(".header-card");
      if (old) old.replaceWith(renderHeaderCard(def));
    }
    // The body-weight field (forms.md §2.3): the subject's card follows a
    // value typed there once it is one the form would save.
    const bw = controls.find((x) => x.f.body_weight);
    S.typedWeight = bw ? {
      subject_id: c.subject.subject_id,
      read: () => {
        const v = bw.ctl.get();
        if (!v || valueProblem(bw.f, v)) return null;
        return { value: v, units: bw.ctl.units, at: currentOccurredDate().getTime(), supersedes: ed.mode === "correct" ? String(ed.entry.event_id) : null };
      },
    } : null;
    if (bw) bw.ctl.input.addEventListener("input", paintWeight);
    occurred.addEventListener("input", paintWeight);
    paintWeight();
    const first = controls[0];
    // (after a save, never away from where the person is typing by now, such
    // as the subject search)
    const elsewhere = () => document.activeElement && document.activeElement !== document.body && !p.contains(document.activeElement);
    if (first && ed.mode === "new") setTimeout(() => !(afterSave && elsewhere()) && (first.ctl.input.querySelector ? (first.ctl.input.querySelector("input") || first.ctl.input) : first.ctl.input).focus(), 0);
  }

  function defaultLabel(localValue) { return localValue ? localValue.replace("T", " ").slice(0, 16) : ""; }
  function markInvalid(node, bad) { node.classList.toggle("invalid", !!bad); }

  async function saveEntry(inst, controls, occurred, label, note, status, tagField) {
    if (inst !== S.inst || inst.saving) return; // one press at a time, of the form on the screen
    if (!S.session) { toast("Sign in first.", "error"); return; }
    // a field's check held back by the press on Save runs now, so that it
    // cannot replace the messages set below
    runAfterPress();
    const ed = inst.ed, bundle = ed.bundle;
    let firstBad = null;
    const values = {}, added = {}; // (added: of fields the entry's version has not)
    for (const { f, ctl, msg, later } of controls) {
      const v = ctl.get();
      // a date and time typed that never happens on its date, or happens
      // twice with no choice of which yet (fieldControl)
      let problem = ctl.problem ? ctl.problem(true) : null;
      if (problem) { /* said beside the field */ }
      else if (!v || !v.trim()) {
        if (later) { if (ed.entry.field_values[f.variable] != null) added[f.variable] = null; } // cleared
        else if (f.required) problem = "is required";
      } else { problem = valueProblem(f, v); (later ? added : values)[f.variable] = v; }
      msg.textContent = problem || "";
      markInvalid(ctl.input, !!problem);
      if (problem && !firstBad) firstBad = ctl.input;
    }
    // The session time: as the page put it, or one the person typed. Typed,
    // it must be a time that happens: one that never does on its date (the
    // clocks go forward) is refused, and of one that happens twice (they go
    // back) the person must have chosen which.
    const occKind = occurredTyped(occurred);
    const never = !!occKind && occKind.kind === "never";
    const undecided = !!occKind && occKind.kind === "twice" && !occurred.dataset.fold;
    if (!(occKind || occurredAsPut(occurred)) || never || undecided) { markInvalid(occurred, true); firstBad = firstBad || occurred; } else markInvalid(occurred, false);
    if (inst.sayRange()) firstBad = firstBad || occurred;
    if (undecided) toast(`${occurred.value.slice(11, 16)} happens twice on that date: choose the first or the second, under the session time.`, "error");
    if (never) toast(`${occurred.value.slice(11, 16)} does not happen on that date (the clocks go forward): change the session time.`, "error");
    const lab = label.value, labProblem = formulaProblem(lab);
    if (!lab.trim() || lab !== lab.trim() || labProblem) { markInvalid(label, true); firstBad = firstBad || label; } else markInvalid(label, false);
    if (labProblem) toast(`The session label ${labProblem}.`, "error");
    const noteText = note.value, noteProblem = formulaProblem(noteText);
    if (noteProblem) { markInvalid(note, true); firstBad = firstBad || note; toast(`The note ${noteProblem}.`, "error"); }
    if (firstBad) { (firstBad.querySelector ? (firstBad.querySelector("input") || firstBad) : firstBad).focus(); status.textContent = "Fix the marked fields."; return; }

    // Nothing in it: most likely a press too many on a form just drawn. An
    // empty entry may be meant, so it is asked, not refused.
    const chosen = tagField.ctl ? tagField.ctl.get() : null;
    if (ed.mode === "new" && !Object.keys(values).length && !noteText.trim() && !(chosen && chosen.length)) {
      inst.saving = true;
      const yes = await askEmpty(lab);
      inst.saving = false;
      if (!yes || inst !== S.inst || !S.session) { status.textContent = "Not saved: the entry is empty."; return; }
    }

    const sf = inst.ctx.subject_form;
    const payload = {
      event_id: inst.id, subject_form_id: String(sf.subject_form_id), occurred_at: occurredText(occurred),
      session_label: lab, values, note: noteText.trim() ? noteText : null,
      supersedes: ed.mode === "correct" ? String(ed.entry.event_id) : null,
      entered_at: new Date().toISOString(),
    };
    // The version of the template the form showed: a new entry that arrives
    // after the subject's form has moved to another version is refused, not
    // stored on a version nobody filled in (a correction keeps its entry's).
    if (ed.mode !== "correct") payload.form_version = bundle.version;
    // ... unless the person has been told so, and chose to have it on that one
    if (inst.keepVersion) payload.keep_form_version = true;
    if (Object.keys(added).length) payload.added = added;
    // The tags chosen, when the picker was there to choose from. Without
    // the list the entry gets its form's own tags (a correction: its entry's).
    if (tagField.ctl) { tagField.ctl.say(""); payload.tags = chosen; }
    // A correction carries the whole note and tag list, so it says which it
    // was made from: the server refuses it (409) when either was changed
    // since the page read the entry, rather than put the old ones back.
    if (ed.mode === "correct") {
      payload.expect_note_value_id = ed.entry.note_value_id == null ? null : ed.entry.note_value_id;
      if (tagField.ctl) payload.expect_tags = (ed.entry.tags || []).slice();
    }
    // occurred_at is sent in UTC ("Z"); the minute the user picked is that
    // instant (a correction's untouched time: as the server gave it, occurredText).
    inst.busy(true);
    status.textContent = "Saving…";
    let item;
    try {
      const bwc = controls.find((x) => x.f.body_weight);
      const weight = bwc && values[bwc.f.variable] != null ? { value: values[bwc.f.variable], units: bwc.ctl.units || null } : null;
      // under this form's id: it takes the place of an earlier save of the
      // form that was refused, which the database never stored
      item = await enqueue("entry", payload, { subject_id: inst.ctx.subject.subject_id, form: sf.form_label, project: sf.project, session_label: lab, version: bundle.version, weight },
        ed.from ? [ed.from.id, ...(ed.from.replaces || [])] : null);
    } catch (e) {
      inst.busy(false);
      if (e instanceof Refused) {
        status.textContent = "Not saved: see the banner at the top. What you typed is kept in the form.";
        paintOffline();
        toast("Not saved. " + e.message, "error");
        return;
      }
      status.textContent = "";
      toast("The entry could not be kept in this browser (" + e.message + "); it was not saved.", "error");
      return;
    }
    inst.edited = false; // it is in the outbox now, whatever becomes of the form
    await sendEntry(item);
  }
  function askEmpty(lab) {
    return openDialog((d, done) => {
      d.appendChild(el("h2", { text: "Save an empty entry?" }));
      d.appendChild(el("p", { text: `Nothing is filled in on this form: no value, no note and no tag. Save an entry for ${lab} all the same?` }));
      const back = el("button", { type: "button", text: "Do not save", onclick: () => done(false) });
      d.appendChild(el("div", { class: "actions" }, back, el("button", { type: "button", text: "Save it empty", onclick: () => done(true) })));
      setTimeout(() => back.focus(), 0);
    }, "forms.enter.save").then((v) => v === true);
  }

  // Send the entry ITEM, just put in the outbox, and say what became of it.
  // The person may have gone on to another animal before the answer is here:
  // the form is redrawn, cleared or marked only while it is the one ITEM was
  // made on (by its id). Otherwise the screen is left alone, and what is
  // said names the entry.
  async function sendEntry(item) {
    const nav = [pickSeq, sfSeq];
    const onScreen = () => (S.inst && S.inst.id === item.id ? S.inst : null);
    const clearForm = () => { if (onScreen()) newEntry(true); };
    const what = () => (onScreen() ? "" : `: ${itemTitle(item)}`);
    const theEntry = () => (onScreen() ? "The entry" : `The entry (${itemTitle(item)})`);
    // While the server is known not to answer, the entry waits for it
    // without this save waiting on the network.
    const offline = S.online === false;
    const res = offline ? { results: {} } : await flush(item.id);
    if (offline) scheduleRetry();
    const left = (await obAll()).find((i) => i.id === item.id);
    if (!left) {
      const out = res.results[item.id] || {};
      const saved = (item.payload.supersedes ? "Correction saved" : "Saved") + what();
      // not sent by this save: sent by another send of the outbox, or discarded on the Unsent tab
      if (!out.outcome) toast(`${theEntry()} is no longer waiting in this browser: it was sent (it is then in the list of entries) or discarded.`, "warn");
      else if (out.outcome === "existing") toast(saved + " (the database already had it).");
      else toast(saved + "." + csvProblem(out.csv), csvProblem(out.csv) ? "warn" : null);
      const sfId = item.payload.subject_form_id;
      if (!onScreen()) { if (S.sfId === sfId) loadHistory(); }
      else {
        // (not when another subject or form has been picked and is on its way)
        if (nav[0] === pickSeq && nav[1] === sfSeq) await selectSubjectForm(sfId, true);
        clearForm(); // when it was not drawn again: a saved form is never left to be saved again
      }
      if (S.subject && S.subject.subject.subject_id === item.summary.subject_id) reloadSubject();
    } else if (left.state === "attention") {
      // The database refused it: nothing was stored. The item stays in the
      // outbox, and the form, if it is still there, as filled in.
      const inst = onScreen();
      // a correction of an entry corrected or withdrawn since (CLB03, CLB10):
      // the list still shows that entry, so it is read again
      const gone = !!item.payload.supersedes && ["CLB03", "CLB10"].includes((res.results[item.id] || {}).refused);
      if (inst) { inst.busy(false); inst.showProblems(left, gone); }
      if (gone && S.sfId === item.payload.subject_form_id) loadHistory();
      if (left.conflict && inst && S.view === "enter" && !$("dialog").open) { await correctionConflict(left); return; }
      if (left.moved) {
        // the card, too, says which version is in use now
        if (S.subject && S.subject.subject.subject_id === left.summary.subject_id) reloadSubject();
        toast(`Not saved${what()}: it was filled in on version ${left.summary.version}, and the subject's form uses version ${left.moved.form_version} by now. ${inst ? "Choose on the form" : "Choose on the Unsent tab"} which one to save it on.`, "error");
        return;
      }
      toast(`Not saved${what()}: ${sentence(left.last_error)} It is kept on the Unsent tab.`, "error");
    } else if (!S.session) {
      // This page's sign-in ended while it was sent (the server says why on
      // the sign-in screen): the entry waits for its author to sign in again.
      toast(`Not sent: this page is signed out. ${theEntry()} is kept in this browser and is sent when ${left.login} signs in again.`, "warn");
      clearForm();
    } else if (left.aside) {
      // The server answered with an error of its own: the entry stepped
      // aside, so it holds up none that is saved after it.
      toast(`Not saved yet${what()}: ${sentence(left.aside.error)} ${theEntry()} is kept on the Unsent tab and tried again later; what you save next is sent meanwhile.`, "error");
      clearForm();
    } else if (behindAside(left, await obAll())) {
      toast(`${theEntry()} is kept in this browser: it is sent after an earlier one about the same entry, which the server could not store (see the Unsent tab).`, "warn");
      clearForm();
    } else {
      // Kept for later: clear the form for the next entry (a correction is
      // not offered twice), and say where the entry is.
      toast(offline ? `Kept in this browser (offline). ${theEntry()} is sent when the server answers and ${left.login} is signed in.`
        : res.busy ? `${theEntry()} is kept in this browser: an earlier one is still being sent, and it is sent after that.`
          : `The server could not be reached. ${theEntry()} is kept in this browser and will be sent automatically.`, "warn");
      clearForm();
    }
  }

  // ------------------------------------------------------------------ tags
  // Tags follow design_docs/tagging.md: namespace:value, lower case, no
  // spaces; a tag written without a colon is a bare tag, stored as
  // tag:<value> and shown without the prefix. The rules are the database's
  // (lab.fn_tag_problem, lab.fn_entry_tag_problems); they are repeated here
  // only so that a mistake shows at once. Nothing typed is rewritten beyond
  // what the rules themselves normalise, case and surrounding spaces: a
  // spelling that would fit is offered, never applied.
  //
  // An entry takes existing tags only. The picker of an entry lists the
  // vocabulary and adds nothing to it; a new tag is made where forms are
  // designed, as a tag of a template or in the tag list on the Templates tab.
  const TAG_NS_RE = /^[a-z][a-z0-9_]{0,31}$/, TAG_VALUE_RE = /^[a-z0-9][a-z0-9_.-]{0,63}$/;
  const T = { tags: [], byTag: new Map(), namespaces: new Map(), at: 0, kept: false, loading: null };
  // lab.fn_canonical_tag's spelling: the letters A-Z in lower case, the ends
  // trimmed, a tag without a colon in the namespace "tag". Nothing outside
  // ASCII is folded: toLowerCase() would turn the Kelvin sign (U+212A) into
  // "k" and so make an ASCII tag of text the database refuses, and what it
  // does to U+0130 depends on the browser's locale. Such a letter stays as
  // typed and is then not a tag (TAG_NS_RE, TAG_VALUE_RE).
  const asciiLower = (text) => (text || "").replace(/[A-Z]/g, (c) => c.toLowerCase());
  const canonicalTag = (text) => { const t = asciiLower((text || "").trim()); return t.includes(":") ? t : "tag:" + t; };
  const displayTag = (tag) => (tag.startsWith("tag:") ? tag.slice(4) : tag);
  const tagNamespace = (tag) => tag.slice(0, tag.indexOf(":"));
  const tagRetired = (tag) => !!(T.byTag.get(tag) || {}).retired;

  // The tags that can be put on an entry, and their namespaces (api/tags),
  // read again when older than a minute. What was read before is kept when
  // the server cannot be reached, and so is the list as last read in this
  // browser (the context store): an entry made offline is chosen from it,
  // and the database checks the choice again when the entry is sent.
  function loadTags(force) {
    if (!force && T.at && (Date.now() - T.at < 60000 || (S.online === false && T.kept))) return Promise.resolve(T);
    if (!T.loading) {
      T.loading = (async () => {
        try {
          const r = await readThrough("api/tags", "tags");
          if (!r.kept || r.at > T.at) {
            T.tags = r.data.tags;
            T.byTag = new Map(r.data.tags.map((t) => [t.tag, t]));
            T.namespaces = new Map(r.data.namespaces.map((n) => [n.namespace, n]));
            T.at = r.at; T.kept = r.kept;
          }
        } catch (e) { /* keep what is known */ }
        T.loading = null;
        return T;
      })();
    }
    return T.loading;
  }

  // What is wrong with TEXT as a new tag for entries, or null. The server
  // has the last word (lab.fn_tag_problem).
  function tagProblem(text) {
    const raw = (text || "").trim();
    if (!raw) return "a tag is required";
    const tag = canonicalTag(raw), ns = tagNamespace(tag), value = tag.slice(ns.length + 1);
    if (!TAG_NS_RE.test(ns)) return `"${raw}" is not a tag: the namespace, before the colon, is a letter followed by up to 31 letters, digits or _`;
    if (!TAG_VALUE_RE.test(value)) return `"${raw}" is not a tag: a tag is up to 64 letters, digits, _ . or -, starting with a letter or a digit, without spaces`;
    const known = T.byTag.get(tag), space = T.namespaces.get(ns);
    if (!space) return `tag namespace ${ns} does not exist, or its tags cannot be put on an entry`;
    if (known) return known.retired ? `tag ${tag} is retired and cannot be assigned` : null;
    if (!space.open_vocabulary) return `namespace ${ns} takes its registered values only: ${T.tags.filter((t) => t.namespace === ns && !t.retired).map((t) => t.value).join(", ") || "none"}`;
    return null;
  }
  // A spelling of TEXT that would be a tag, when spaces inside it are all
  // that is wrong; offered for the person to choose, never applied for them.
  function tagSuggestion(text) {
    const raw = (text || "").trim();
    if (!/\s/.test(raw)) return null;
    const tag = canonicalTag(raw.replace(/\s+/g, "_"));
    const ns = tagNamespace(tag);
    return TAG_NS_RE.test(ns) && TAG_VALUE_RE.test(tag.slice(ns.length + 1)) ? tag : null;
  }

  function tagChip(tag, cls, title, onRemove) {
    const info = T.byTag.get(tag) || {};
    return el("span", { class: "chip tag" + (cls ? " " + cls : "") + (info.retired ? " retired" : ""), title: [title, info.retired ? "retired" : null, info.description].filter(Boolean).join(" · ") || null },
      displayTag(tag),
      onRemove ? el("button", { type: "button", class: "chip-x", "aria-label": `Remove tag ${displayTag(tag)}`, title: "Remove", onclick: onRemove, text: "×" }) : null);
  }

  // The chosen tags as chips, and a box that lists the vocabulary as you
  // type (↑ ↓ Enter). opts:
  //   chosen    the tags chosen (canonical)
  //   fixed     Map tag -> why, for chosen tags that cannot be taken off
  //   locked    Map tag -> why, for tags shown but not part of the choice
  //             (the form's own tags)
  //   allowNew  a tag that is not in the vocabulary may be chosen: only
  //             where forms are designed
  //   onChange  called after every change
  function tagPicker(opts) {
    let chosen = [...(opts.chosen || [])];
    const fixed = opts.fixed || new Map(), locked = opts.locked || new Map();
    const chips = el("span", { class: "tag-chips" });
    const input = el("input", { type: "text", id: opts.id, class: "tag-input", autocomplete: "off", spellcheck: "false", role: "combobox", "aria-expanded": "false", "aria-autocomplete": "list",
      placeholder: opts.allowNew ? "Choose a tag, or type a new one" : "Choose a tag" });
    const list = el("ul", { class: "results", role: "listbox", hidden: true });
    const msg = el("div", { class: "msg" });
    const node = el("div", { class: "tag-picker" }, el("div", { class: "tag-row" }, chips, el("div", { class: "suggest grow" }, input, list)), msg);
    let rows = [], active = -1;

    const say = (text, warn) => { msg.textContent = text || ""; msg.classList.toggle("warn", !!warn); };
    const draw = () => {
      clear(chips);
      for (const [t, why] of locked) chips.appendChild(tagChip(t, "locked", `${displayTag(t)} ${why}`));
      for (const t of chosen) chips.appendChild(fixed.has(t) ? tagChip(t, "locked", `${displayTag(t)} ${fixed.get(t)}`) : tagChip(t, null, null, () => remove(t)));
    };
    const changed = () => { draw(); if (opts.onChange) opts.onChange(chosen.slice().sort()); };
    function remove(tag) { chosen = chosen.filter((t) => t !== tag); say(""); changed(); input.focus(); }
    function add(tag) {
      if (chosen.includes(tag) || locked.has(tag)) { input.value = ""; close(); return; }
      const ns = tagNamespace(tag);
      const single = ((T.byTag.get(tag) || T.namespaces.get(ns) || {}).cardinality) === "single";
      say("");
      if (single) {
        // one tag of the namespace on an entry: a tag that cannot be taken
        // off stays, any other makes way
        const stays = [...locked.keys(), ...fixed.keys()].find((t) => tagNamespace(t) === ns);
        if (stays) { say(`${displayTag(tag)} cannot be chosen: namespace ${ns} allows one tag on an entry, and ${displayTag(stays)} ${locked.get(stays) || fixed.get(stays)}.`); return; }
        const gone = chosen.filter((t) => tagNamespace(t) === ns);
        if (gone.length) { chosen = chosen.filter((t) => tagNamespace(t) !== ns); say(`${displayTag(tag)} replaces ${gone.map(displayTag).join(", ")}: namespace ${ns} allows one tag on an entry.`, true); }
      }
      chosen.push(tag);
      input.value = ""; close(); changed();
    }

    function candidates() {
      const q = asciiLower(input.value.trim()), q2 = q.replace(/\s+/g, "_");
      const pool = T.tags.filter((t) => !t.retired && !chosen.includes(t.tag) && !locked.has(t.tag));
      const hits = pool.filter((t) => !q || t.display.includes(q) || t.tag.includes(q) || t.display.includes(q2));
      hits.sort((a, b) => (b.display.startsWith(q) - a.display.startsWith(q)));
      const out = hits.slice(0, 40).map((t) => ({ tag: t.tag, info: t }));
      if (hits.length > 40) out.push({ text: `${hits.length - 40} more: type to narrow the list.` });
      if (!q) { if (!out.length) out.push({ text: pool.length || !T.tags.length ? (opts.allowNew ? "No tags yet: type a new one." : "There are no tags yet. A tag is made on the Templates tab.") : "Every tag is chosen already." }); return out; }
      const exact = canonicalTag(q);
      if (T.byTag.has(exact) || chosen.includes(exact) || locked.has(exact)) {
        if (tagRetired(exact)) out.push({ text: `Tag ${displayTag(exact)} is retired and cannot be chosen.` });
        return out;
      }
      if (!opts.allowNew) {
        // an entry takes existing tags only
        if (!out.length) out.push({ text: `No existing tag matches "${q}". A new tag is made on the Templates tab, not while filling in a form.` });
        return out;
      }
      const problem = tagProblem(q), better = tagSuggestion(q);
      if (!problem) out.push({ tag: exact, fresh: true });
      else {
        out.push({ text: problem });
        if (better && !T.byTag.has(better) && !tagProblem(displayTag(better))) out.push({ tag: better, fresh: true, offered: true });
      }
      return out;
    }
    function open() {
      rows = candidates();
      active = rows.findIndex((r) => r.tag);
      clear(list);
      rows.forEach((r, i) => {
        if (!r.tag) { list.appendChild(el("li", { class: "muted note", role: "presentation", text: r.text })); return; }
        const policy = r.info ? [r.info.cardinality === "single" && r.info.namespace !== "tag" ? "one per entry" : null, r.info.mutability === "immutable" ? "cannot be taken off again" : null, r.info.description].filter(Boolean).join(" · ") : "";
        list.appendChild(el("li", { class: i === active ? "active" : null, role: "option", onmousedown: (e) => { e.preventDefault(); add(r.tag); } },
          r.fresh ? el("span", { class: "muted", text: r.offered ? "Use the new tag " : "New tag: " }) : null,
          el("strong", { text: displayTag(r.tag) }),
          policy ? el("span", { class: "muted small", text: " " + policy }) : null));
      });
      list.hidden = false; input.setAttribute("aria-expanded", "true");
    }
    function close() { list.hidden = true; input.setAttribute("aria-expanded", "false"); }
    function move(d) {
      const pick = rows.map((r, i) => (r.tag ? i : -1)).filter((i) => i >= 0);
      if (!pick.length) return;
      const at = pick.indexOf(active);
      active = pick[(at + d + pick.length) % pick.length];
      [...list.children].forEach((li, i) => li.classList.toggle("active", i === active));
      if (list.children[active]) list.children[active].scrollIntoView({ block: "nearest" });
    }
    input.addEventListener("focus", () => { loadTags().then(() => { if (document.activeElement === input) open(); }); });
    input.addEventListener("input", () => { say(""); open(); });
    input.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); if (list.hidden) open(); else move(e.key === "ArrowDown" ? 1 : -1); }
      else if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); if (!list.hidden && rows[active] && rows[active].tag) add(rows[active].tag); }
      else if (e.key === "Escape" && !list.hidden) { e.stopPropagation(); e.preventDefault(); close(); }
    });
    // closed a moment after the box is left, unless the focus is back by
    // then (taking a tag off moves it away and back)
    input.addEventListener("blur", () => setTimeout(() => { if (document.activeElement !== input) close(); }, 150));
    draw();
    return { node, input, get: () => chosen.slice().sort(), say };
  }

  // Which of an entry's tags are whose. FORMTAGS are the tags its form
  // version puts on every entry; CURRENT the tags the entry has (null for
  // an entry not stored yet). locked: the form's own, shown and not part of
  // the choice. chosen: the others; fixed: those of them in an immutable
  // namespace. With DROPRETIRED (a correction, which carries no retired
  // tag) retired ones are listed in dropped instead.
  function entryTagSets(formTags, current, dropRetired) {
    const locked = new Map(), fixed = new Map(), chosen = [], dropped = [];
    for (const t of formTags) if (current ? current.includes(t) : !tagRetired(t)) locked.set(t, "is put on every entry by the form");
    for (const t of current || []) {
      if (formTags.includes(t)) continue;
      if (dropRetired && tagRetired(t)) { dropped.push(t); continue; }
      chosen.push(t);
      if ((T.byTag.get(t) || {}).mutability === "immutable") fixed.set(t, `cannot be taken off: namespace ${tagNamespace(t)} is immutable`);
    }
    return { locked, fixed, chosen, dropped, skipped: current ? [] : formTags.filter(tagRetired) };
  }

  // The Tags field of the entry form. FIELD.ctl is the picker once the
  // vocabulary is here; without it the entry is sent without a tag list,
  // and gets the form's own tags (a correction: the tags of its entry).
  // GIVEN: the tags chosen on the refused entry a new one goes on from.
  async function buildEntryTags(box, field, formTags, entry, onChange, given) {
    await loadTags();
    if (!box.isConnected && !AWAY.contains(box)) return; // the form was drawn again meanwhile
    clear(box);
    if (!T.at) {
      box.appendChild(el("div", { class: "help", text: "The tags cannot be listed while the server cannot be reached. " + (entry ? "The correction keeps the tags of the entry." : "The entry gets the form's own tags, if it has any; add others later with Tags, in the list of entries.") }));
      return;
    }
    const sets = entryTagSets(formTags, entry ? entry.tags || [] : null, !!entry);
    for (const t of given || []) { if (formTags.includes(t)) continue; if (tagRetired(t)) sets.dropped.push(t); else sets.chosen.push(t); }
    field.ctl = tagPicker({ id: "f-tags", chosen: sets.chosen, fixed: sets.fixed, locked: sets.locked, allowNew: false, onChange });
    box.appendChild(field.ctl.node);
    if (sets.skipped.length) box.appendChild(el("div", { class: "help", text: `Retired, so no longer put on new entries by the form: ${sets.skipped.map(displayTag).join(", ")}.` }));
    if (sets.dropped.length) box.appendChild(el("div", { class: "help", text: `Retired, so not carried ${entry ? "into the correction" : "over"}: ${sets.dropped.map(displayTag).join(", ")}.` }));
  }

  // Change the tags of an entry already made, without a correction. The
  // change names the tags the page showed for the entry (expect_tags): when
  // it has others by then, the server writes nothing (409, with the tags as
  // they now are), and the dialog, still open with what was chosen, shows
  // them and asks. It needs the server (no outbox).
  async function editTags(entry) {
    let formTags = S.ctx.form.definition.tags || [];
    if (entry.form_version !== S.ctx.form.version) {
      try { formTags = (await api("GET", "api/form" + q({ name: entry.form_name, version: entry.form_version }))).definition.tags || []; } catch (e) { toast(e instanceof NetError ? "The server cannot be reached." : e.message, "error"); return; }
    }
    await loadTags(true);
    if (!T.at) { toast("The tags cannot be listed while the server cannot be reached.", "error"); return; }
    const sets = entryTagSets(formTags, entry.tags || [], false);
    const picker = tagPicker({ id: "dlg-tags", chosen: sets.chosen, fixed: sets.fixed, locked: sets.locked, allowNew: false });
    let expect = (entry.tags || []).slice(), changed = false;
    const saved = await openDialog((d, done) => {
      d.appendChild(el("h2", { text: "Tags" }));
      d.appendChild(el("p", { class: "muted", text: `Entry of ${entry.session_label}. Choose from the existing tags; every change is kept in the entry's tag history.${sets.locked.size ? " The form's own tags stay." : ""}` }));
      d.appendChild(picker.node);
      const changedBox = el("div", { class: "review-list", hidden: true });
      d.insertBefore(changedBox, picker.node);
      const ok = el("button", { type: "button", class: "primary", text: "Save" });
      const cancel = el("button", { type: "button", text: "Cancel", onclick: () => done(null) });
      ok.addEventListener("click", async () => {
        ok.disabled = true;
        try {
          const out = await api("POST", "api/entry/tags", { event_id: String(entry.event_id), tags: picker.get(), expect_tags: expect });
          done(out);
        } catch (e) {
          ok.disabled = false;
          if (e instanceof ApiError && e.status === 409 && e.data.code === "entry_changed" && Array.isArray(e.data.tags_now)) {
            // what is pressed next replaces the tags shown here; others by then are asked about again
            expect = e.data.tags_now; changed = true;
            clear(changedBox).appendChild(el("div", { class: "review-item", id: "tags-now" },
              el("div", { class: "title", text: "Someone changed the tags of this entry meanwhile, so yours have not been saved. The tags now:" }),
              el("div", { class: "note-text", text: expect.map(displayTag).join(", ") || "none" }),
              el("div", { class: "small muted", text: "Your choice is below. Replace them with it, change it first, or keep them as they are now." })));
            changedBox.hidden = false;
            picker.say("");
            ok.textContent = "Replace them with mine"; cancel.textContent = "Keep the tags as they are now";
            cancel.focus();
            return;
          }
          picker.say(e instanceof NetError ? "The server cannot be reached; change the tags when it answers again." : ((e.data && e.data.problems) || []).map((p) => p.problem).join("; ") || e.message);
        }
      });
      d.appendChild(el("div", { class: "actions" }, ok, cancel));
      setTimeout(() => picker.input.focus(), 0);
    }, "forms.note");
    if (!saved) {
      if (changed) { toast("The tags stay as they are now; yours were not saved."); loadHistory(); }
      return;
    }
    toast((saved.outcome === "unchanged" ? "The tags are as they were." : "Tags saved.") + csvProblem(saved.csv), csvProblem(saved.csv) ? "warn" : null);
    loadHistory();
  }

  // The lab's tags for entries, on the Templates tab: where a new tag is
  // made (lab.fn_register_tag, through api/tag/register).
  function tagListCard() {
    const card = el("div", { class: "card" });
    card.appendChild(helpLink("forms.templates.tags", "card-help"));
    card.appendChild(el("h2", { text: "Tags" }));
    card.appendChild(el("p", { class: "muted", text: "The tags a template can put on every entry, and that people choose from when they fill in a form. A tag is lower case, without spaces: baseline_training, or in a namespace, topic:tonotopy. A new tag is added here or by a template, never while filling in a form." }));
    const input = el("input", { type: "text", placeholder: "new tag, e.g. hardware_issue", spellcheck: "false", autocomplete: "off", "aria-label": "New tag" });
    const btn = el("button", { type: "button", text: "Add tag", disabled: true });
    const msg = el("div", { class: "msg" });
    const offer = el("span");
    const body = el("div", { class: "tag-groups" });
    const check = () => {
      const text = input.value.trim(), exists = text && T.byTag.has(canonicalTag(text)) && !tagRetired(canonicalTag(text));
      const problem = text && !exists ? tagProblem(text) : null, better = problem ? tagSuggestion(text) : null;
      msg.textContent = exists ? `${displayTag(canonicalTag(text))} is a tag already.` : problem || "";
      msg.classList.toggle("warn", !!exists);
      clear(offer);
      if (better) offer.appendChild(el("button", { type: "button", class: "link", text: `Use ${displayTag(better)}`, onclick: () => { input.value = displayTag(better); check(); input.focus(); } }));
      btn.disabled = !text || !!exists || !!problem;
    };
    const fill = () => {
      clear(body);
      if (!T.at) { body.appendChild(el("p", { class: "muted", text: "The tags cannot be listed while the server cannot be reached." })); return; }
      for (const n of T.namespaces.values()) {
        const tags = T.tags.filter((t) => t.namespace === n.namespace);
        const policy = [n.cardinality === "single" ? "one per entry" : null, n.mutability === "immutable" ? "cannot be taken off again" : null, n.open_vocabulary ? null : "registered values only"].filter(Boolean).join(", ");
        body.appendChild(el("div", { class: "tag-group" },
          el("div", { class: "small" }, el("strong", { text: n.namespace === "tag" ? "Tags without a namespace" : n.namespace + ":" }), el("span", { class: "muted", text: " " + [policy, n.namespace !== "tag" ? n.description : null].filter(Boolean).join(" · ") })),
          el("div", { class: "tag-chips" }, tags.length ? tags.map((t) => tagChip(t.tag)) : el("span", { class: "muted small", text: "none yet" }))));
      }
      check();
    };
    const add = async () => {
      if (btn.disabled) return;
      btn.disabled = true;
      try {
        const out = await api("POST", "api/tag/register", { tag: input.value.trim() });
        toast(out.is_new ? `Tag ${out.display} added.` : `${out.display} is a tag already.`);
        input.value = "";
        await loadTags(true);
        fill();
      } catch (e) { msg.textContent = e instanceof NetError ? "The server cannot be reached." : e.message; msg.classList.remove("warn"); btn.disabled = false; }
    };
    input.addEventListener("input", check);
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); add(); } });
    btn.addEventListener("click", add);
    card.appendChild(el("div", { class: "row gap" }, el("div", { class: "grow tag-new" }, input), btn, offer));
    card.appendChild(msg);
    card.appendChild(body);
    loadTags(true).then(fill);
    return card;
  }

  // The template's own tags, in the builder: given to every entry made on it.
  function tagsEditor(b, changed) {
    const card = el("div", { class: "card" });
    card.appendChild(helpLink("forms.templates.tags", "card-help"));
    card.appendChild(el("h2", { text: "Tags on every entry" }));
    card.appendChild(el("p", { class: "small muted", text: "Every entry made on this template is given these tags, for example perceptual_learning. Choose existing tags, or type a new one: it joins the lab's tags when the template is published. The tags a person adds while filling in are chosen from the existing tags." }));
    const box = el("div", null, el("div", { class: "help", text: "Loading the tags…" }));
    card.appendChild(box);
    loadTags().then(() => {
      if (S.builder !== b) return;
      const picker = tagPicker({ chosen: b.def.tags || [], allowNew: true, onChange: (tags) => { b.def.tags = tags; changed(); } });
      clear(box).appendChild(picker.node);
    });
    return card;
  }

  // ---------------------------------------------------------- history
  async function loadHistory() {
    const p = $("history-panel");
    if (!S.sfId) { p.hidden = true; return; }
    const sfId = S.sfId;
    try {
      if (S.online === false) throw new NetError("offline");
      const out = await api("GET", "api/entries" + q({ subject_form: sfId }));
      // another form picked since, or this one not drawn yet (its own drawing lists its entries)
      if (sfId !== S.sfId || !S.ctx || String(S.ctx.subject_form.subject_form_id) !== sfId) return;
      S.entries = out.entries;
      S.entryColumns = out.columns; S.entryVersions = out.versions;
      S.entriesMore = !!out.more;
      S.entriesFor = sfId;
    } catch (e) {
      // the list shown stays; with none for this form, say why there is none
      if (e instanceof NetError && S.entriesFor !== S.sfId) {
        clear(p).hidden = false;
        p.appendChild(el("div", { class: "card" }, el("h2", { text: "Entries on this form" }), el("p", { class: "muted", text: "The entries on this form are listed, and can be corrected or withdrawn, while the server can be reached." })));
      }
      return;
    }
    renderHistory();
  }

  function renderHistory() {
    const p = clear($("history-panel"));
    p.hidden = false;
    const card = el("div", { class: "card" });
    card.appendChild(helpLink("forms.entries", "card-help"));
    // The server lists the newest entries only, and says when there are more.
    card.appendChild(el("h2", { text: S.entriesMore ? `Entries on this form (the newest ${S.entries.length}; there are more)` : `Entries on this form (${S.entries.length})` }));
    if (S.entriesMore) card.appendChild(el("p", { class: "alert", text: `Only the newest ${S.entries.length} entries are listed here. The older ones are in the database and in the subject's CSV file, but cannot be corrected, re-tagged, given a new note or withdrawn from this list.` }));
    if (!S.entries.length) { card.appendChild(el("p", { class: "muted", text: "None yet." })); p.appendChild(card); return; }
    // Every field of the versions the entries were made on, in the CSV's order.
    const fields = S.entryColumns;
    const thead = el("tr", null, el("th", { class: "stick-left", text: "Session" }), el("th", { text: "Label" }), ...fields.map((f) => el("th", { class: "field-head", title: "Stored under " + f.variable, text: fieldTitle(f) })), el("th", { text: "Tags" }), el("th", { text: "Note" }), el("th", { text: "Entered by" }), el("th", { class: "stick-right", text: "" }));
    // A value as stored, with the label its version gives it; where the version
    // of the entry does not have the field, that is said: it is not a blank.
    const cell = (e, f) => {
      const own = S.entryVersions[String(e.form_version)] || { variables: [], labels: {} }, asked = own.variables.includes(f.variable);
      const v = e.field_values[f.variable];
      if (v == null) return el("td", null, asked ? null : el("span", { class: "not-asked", text: `not on v${e.form_version}` }));
      const label = ((asked ? own.labels[f.variable] : f.labels) || {})[v];
      return el("td", null, v, label ? el("span", { class: "small muted", text: ` ${label}` }) : null,
        asked ? null : el("span", { class: "chip added-later", title: `Version ${e.form_version} of the form, which this entry was made on, does not have this field: the value was filled in afterwards.`, text: "added later" }));
    };
    const ownTags = S.ctx.form.definition.tags || [];
    const tbody = el("tbody");
    for (const e of S.entries) {
      const tr = el("tr", { class: "focusable", tabindex: 0 });
      tr._entry = e;
      tr.appendChild(el("td", { class: "stick-left", text: fmtDateTime(e.occurred_at) }));
      tr.appendChild(el("td", { text: e.session_label }, e.supersedes ? el("span", { class: "chip", title: "corrected", text: "corrected" }) : null, e.form_version !== S.ctx.subject_form.form_version ? el("span", { class: "chip", text: "v" + e.form_version }) : null));
      for (const f of fields) tr.appendChild(cell(e, f));
      tr.appendChild(el("td", { class: "tag-cell" }, (e.tags || []).map((t) => (ownTags.includes(t) ? tagChip(t, "locked", "put on every entry by the form") : tagChip(t)))));
      tr.appendChild(el("td", { class: "note-cell", text: e.note || "" }));
      tr.appendChild(el("td", { class: "small", text: e.entered_by || e.recorded_login || "" }));
      tr.appendChild(el("td", { class: "stick-right" }, el("div", { class: "row gap row-actions" },
        el("button", { type: "button", onclick: () => startCorrection(e), text: "Correct" }),
        el("button", { type: "button", onclick: () => editNote(e), text: "Note", title: "Change the note (Ctrl+E)" }),
        el("button", { type: "button", onclick: () => editTags(e), text: "Tags", title: "Change the tags" }),
        el("button", { type: "button", onclick: () => noteHistory(e), class: "link", text: "history" }),
        el("button", { type: "button", class: "danger", onclick: () => withdraw(e), text: "Withdraw" }))));
      tbody.appendChild(tr);
    }
    card.appendChild(el("div", { class: "table-wrap" }, el("table", null, el("thead", null, thead), tbody)));
    p.appendChild(card);
  }

  async function startCorrection(entry) {
    let bundle = S.ctx.form;
    const inst = S.inst;
    if (inst && inst.saving) { toast("The entry on the form is still being saved.", "warn"); return; }
    const left = await leaveForm();
    if (!left) return;
    if (entry.form_version !== bundle.version) {
      try { bundle = await api("GET", "api/form" + q({ name: entry.form_name, version: entry.form_version })); } catch (e) { toast(e.message, "error"); return; }
      if (S.inst !== inst || (inst && inst.saving)) return; // another form was opened, or this one saved, meanwhile
      if (!(await leaveForm(left)) || S.inst !== inst) return;
    }
    S.edit = { mode: "correct", entry, bundle };
    renderEntry();
    $("entry-panel").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  // Run FN while this page holds the outbox (the lock a send holds too).
  const outboxLocked = (fn) => (navigator.locks ? navigator.locks.request("caraslab-forms-outbox", fn) : fn());

  // A change of an entry's note names the note it replaces: expect_value_id,
  // the note_value_id the page showed for the entry (null: it had none). The
  // server writes nothing when the note is another one by then (409, with
  // the note as it now is), so a change made offline and sent hours later
  // never writes over a note someone wrote meanwhile: noteConflict shows
  // both and the person decides.
  async function editNote(entry) {
    const eid = String(entry.event_id), about = S.ctx; // (another subject may be shown by the time the text is written)
    // A change of this note that still waits here is what the person wrote
    // last: it is what is edited, and the new text takes its place, naming
    // the note the first of them replaces (the note the page shows is still
    // that one).
    const earlier = (await obAll()).filter((i) => i.kind === "note" && i.payload.event_id === eid && i.state === "waiting" && S.session && i.login === S.session.login);
    const shown = earlier.length ? earlier[earlier.length - 1].payload.note : entry.note;
    const expect = earlier.length ? earlier[0].payload.expect_value_id : (entry.note_value_id == null ? null : entry.note_value_id);
    const text = await inputDialog("Note", `Entry of ${entry.session_label}. The earlier note is kept in the entry's history.` + (earlier.length ? " Your last change of this note has not been sent yet: it is shown here, and what you save takes its place." : ""), shown || "", true, "Save", "forms.note");
    if (text === null) return;
    const problem = formulaProblem(text);
    if (problem) { toast(`The note ${problem}.`, "error"); return; }
    let item;
    try {
      item = await outboxLocked(async () => {
        const added = await enqueue("note", { event_id: eid, note: text.trim() ? text : null, expect_value_id: expect }, { subject_id: about.subject.subject_id, form: about.subject_form.form_label, session_label: entry.session_label, what: "note" });
        // only once the new one is kept; one sent meanwhile is no longer there
        for (const old of earlier) await obIfStill(old, true);
        return added;
      });
    } catch (e) {
      toast(e instanceof Refused ? "The note was not changed. " + e.message.replace(/; the form keeps what you typed\.$/, ".") : "The note change could not be kept in this browser (" + e.message + ").", "error");
      return;
    }
    if (S.online === false) scheduleRetry(); else await flush();
    await afterNoteSend(item.id);
  }
  // Say what became of the note change ID after a send.
  async function afterNoteSend(id) {
    const left = (await refreshOutboxCount()).find((i) => i.id === id);
    if (!left) { toast("Note saved."); if (S.view === "enter" && S.sfId) loadHistory(); return; }
    if (left.state === "attention" && left.conflict && !$("dialog").open) { await noteConflict(left); return; }
    if (left.state === "attention") toast(`The note was not changed (${itemTitle(left)}): ${sentence(left.last_error)} Your text is kept on the Unsent tab.`, "error");
    else if (left.aside) toast(`The note was not changed yet (${itemTitle(left)}): ${sentence(left.aside.error)} The change is kept on the Unsent tab and tried again later.`, "error");
    else if (behindAside(left, await obAll())) toast("The note change is kept in this browser: it is sent after an earlier one about the same entry, which the server could not store (see the Unsent tab).", "warn");
    else toast(S.session ? "The server could not be reached; the note change will be sent automatically." : "Not sent: this page is signed out. The note change is kept in this browser and is sent when you sign in again.", "warn");
  }

  // The note as the server says it now is, with a note change it refused
  // (api/entry/note, 409): exactly these keys, or it is not kept.
  function noteNowOk(n) {
    return isPlain(n) && !keysProblems(n, "", ["value_id", "note", "set_at", "set_login", "set_by"], []).length
      && (n.value_id === null || wholeFrom(n.value_id, 1)) && [n.note, n.set_at, n.set_login, n.set_by].every(textOrNull);
  }
  // A note change the server did not take because the note was changed
  // after this page read it. Nothing was written, and the change stays in
  // the outbox, refused, until its author decides here: both notes are
  // shown, and the choice is to replace the note as it now is (the change
  // is sent again, naming that note as the one it replaces, so a third
  // change meanwhile is asked about again), to keep it (the change is
  // discarded), or to decide later (it stays on the Unsent tab).
  async function noteConflict(item) {
    const now = item.conflict, sm = item.summary;
    const who = now.set_by || now.set_login;
    const choice = await openDialog((d, done) => {
      d.appendChild(el("h2", { text: "The note was changed meanwhile" }));
      d.appendChild(el("p", { text: `${[sm.subject_id, sm.form, sm.session_label].filter(Boolean).join(" · ")}: the note of this entry was changed after this page read it, so yours has not been saved. Nothing is lost: every note stays in the entry's history.` }));
      d.appendChild(el("div", { class: "review-list" },
        el("div", { class: "review-item", id: "note-now" },
          el("div", { class: "title", text: "The note now" + (now.value_id === null ? "" : ` (${now.note === null ? "cleared" : "written"}${who ? " by " + who : ""}${now.set_at ? ", " + fmtDateTime(now.set_at) : ""})`) }),
          el("div", { class: now.note === null ? "muted" : "note-text", text: now.note === null ? "The entry has no note." : now.note })),
        el("div", { class: "review-item", id: "note-mine" },
          el("div", { class: "title", text: `Yours (written ${fmtDateTime(item.created_at)}, as ${item.login})` }),
          el("div", { class: item.payload.note === null ? "muted" : "note-text", text: item.payload.note === null ? "Clears the note." : item.payload.note }))));
      const later = el("button", { type: "button", text: "Decide later", onclick: () => done(null) });
      d.appendChild(el("div", { class: "actions" },
        el("button", { type: "button", class: "primary", text: "Replace it with mine", onclick: () => done("mine") }),
        el("button", { type: "button", text: "Keep the note as it is now", onclick: () => done("theirs") }), later));
      d.appendChild(el("p", { class: "small muted", text: "Until you decide, your change is kept on the Unsent tab and is not sent." }));
      setTimeout(() => later.focus(), 0);
    }, "forms.conflict");
    if (choice === "theirs") {
      const gone = await outboxLocked(() => obIfStill(item, true));
      await refreshOutboxCount();
      toast(gone ? "The note stays as it is now; your change was discarded." : "Your change is no longer in the outbox as shown.", gone ? null : "warn");
      if (S.view === "enter" && S.sfId) loadHistory();
      return;
    }
    if (choice !== "mine") { toast("Your note change is kept on the Unsent tab until you decide.", "warn"); return; }
    if (!S.session || S.session.login !== item.login) { toast("Not sent: this page is not signed in as " + item.login + ".", "error"); return; }
    // the same change, now naming the note shown here as the one it replaces
    if (!(await waitAgain(item, Object.assign({}, item.payload, { expect_value_id: now.value_id })))) return;
    if (S.online === false) scheduleRetry(); else await flush();
    await afterNoteSend(item.id);
  }
  // Put the refused ITEM back to waiting with PAYLOAD, if it is still in the
  // outbox as it was shown; returns the item as it is now, or null (said).
  async function waitAgain(item, payload) {
    const again = Object.assign({}, item, { state: "waiting", last_error: null, problems: null, payload });
    delete again.conflict;
    delete again.moved;
    const put = await outboxLocked(async () => {
      const cur = (await obAll()).find((i) => i.id === item.id);
      if (!cur || cur.seq !== item.seq || contentOf(cur) !== contentOf(item)) return false;
      await obPut(again);
      return true;
    });
    if (put) return again;
    await refreshOutboxCount();
    toast("Your change is no longer in the outbox as shown.", "warn");
    return null;
  }

  // The note and the tags of an entry as the server says they now are, with
  // a correction it refused (api/entry/submit, 409 entry_changed).
  function entryNowOk(n) {
    return isPlain(n) && !keysProblems(n, "", ["note", "tags"], []).length && noteNowOk(n.note)
      && Array.isArray(n.tags) && n.tags.every((t) => typeof t === "string" && t);
  }
  // A correction the server did not take because the note or the tags of the
  // entry were changed after this page read them: the correction carries
  // both whole, and would have put the old ones back. Nothing was written.
  // It stays in the outbox, refused, until its author decides here, for
  // what was changed only: as it is now, or as in the correction (which is
  // sent again naming what is shown here as what it replaces, so a third
  // change meanwhile is asked about again).
  async function correctionConflict(item) {
    const now = item.conflict, p = item.payload;
    if (S.inst && S.inst.id === item.id && S.inst.edited) { toast("The correction has been changed on the form since: save it from there (Enter data), and decide then.", "warn"); return; }
    const noteChanged = now.note.value_id !== p.expect_note_value_id;
    const tagsChanged = !!p.tags && [...now.tags].sort().join(" ") !== [...p.expect_tags].sort().join(" ");
    const what = [noteChanged ? "note" : null, tagsChanged ? "tags" : null].filter(Boolean).join(" and the ");
    const who = now.note.set_by || now.note.set_login;
    const box = (id, title, text) => el("div", { class: "review-item", id }, el("div", { class: "title", text: title }), el("div", { class: "note-text", text }));
    const shownTags = (tags) => tags.map(displayTag).join(", ") || "none";
    const choice = await openDialog((d, done) => {
      d.appendChild(el("h2", { text: `The ${what} of this entry changed meanwhile` }));
      d.appendChild(el("p", { text: `${itemTitle(item)}: someone changed the ${what} after this page read the entry, so your correction has not been saved. The values you corrected are kept with either choice.` }));
      d.appendChild(el("div", { class: "review-list" },
        noteChanged ? [box("corr-note-now", "The note now" + (now.note.value_id === null ? "" : ` (${now.note.note === null ? "cleared" : "written"}${who ? " by " + who : ""}${now.note.set_at ? ", " + fmtDateTime(now.note.set_at) : ""})`), now.note.note === null ? "The entry has no note." : now.note.note),
          box("corr-note-mine", "The note in your correction", p.note === null ? "No note." : p.note)] : null,
        tagsChanged ? [box("corr-tags-now", "The tags now", shownTags(now.tags)),
          box("corr-tags-mine", "The tags in your correction, besides the form's own", shownTags(p.tags))] : null));
      const later = el("button", { type: "button", text: "Decide later", onclick: () => done(null) });
      d.appendChild(el("div", { class: "actions" },
        el("button", { type: "button", class: "primary", text: `Save, keeping the ${what} as now`, onclick: () => done("theirs") }),
        el("button", { type: "button", text: `Save with my ${what}`, onclick: () => done("mine") }), later));
      d.appendChild(el("p", { class: "small muted", text: "Until you decide, your correction is kept on the Unsent tab and is not sent." }));
      setTimeout(() => later.focus(), 0);
    }, "forms.conflict");
    if (choice !== "theirs" && choice !== "mine") { toast("Your correction is not saved: it is kept on the Unsent tab until you decide.", "warn"); return; }
    if (!S.session || S.session.login !== item.login) { toast("Not sent: this page is not signed in as " + item.login + ".", "error"); return; }
    const payload = Object.assign({}, p, { expect_note_value_id: now.note.value_id });
    if (noteChanged && choice === "theirs") payload.note = now.note.note;
    if (tagsChanged && choice === "mine") payload.expect_tags = now.tags;
    // without a tag list a correction keeps the tags its entry has
    if (tagsChanged && choice === "theirs") { delete payload.tags; delete payload.expect_tags; }
    const inst = S.inst && S.inst.id === item.id ? S.inst : null;
    if (inst) { if (inst.saving) return; inst.busy(true); }
    const again = await waitAgain(item, payload);
    if (again) await sendEntry(again); else if (inst) inst.busy(false);
  }

  async function noteHistory(entry) {
    let hist;
    try { hist = (await api("GET", "api/note-history" + q({ event_id: String(entry.event_id) }))).history; } catch (e) { toast(e.message, "error"); return; }
    const body = el("div", null, hist.length ? el("table", null,
      el("thead", null, el("tr", null, el("th", { text: "When" }), el("th", { text: "Note" }), el("th", { text: "By" }))),
      el("tbody", null, hist.map((h) => el("tr", null, el("td", { class: "small", text: fmtDateTime(h.set_at) }), el("td", { class: "note-cell", text: h.op === "unset" ? "(cleared)" : h.value_text }), el("td", { class: "small", text: h.set_by || h.set_login || "" }))))) : el("p", { class: "muted", text: "This entry has never had a note." }));
    await infoDialog("Note history", body, "forms.note");
  }

  async function withdraw(entry) {
    const reason = await inputDialog("Withdraw this entry?", `The entry of ${entry.session_label} leaves the form's entries and the CSV file. It stays in the database with the reason. Use this for an entry made in error (twice, or on the wrong subject), not to change a value -- use Correct for that.`, "", false, "Withdraw", "forms.withdraw");
    if (reason === null) return;
    if (!reason.trim()) { toast("Say why the entry is withdrawn.", "error"); return; }
    const sfId = S.sfId;
    // its correction, when that is what the form holds, goes with it
    const correcting = !!S.inst && !!S.inst.ed.entry && S.inst.ed.entry.event_id === entry.event_id;
    const left = correcting ? await leaveForm(null, "A withdrawn entry takes no correction.") : null;
    if (correcting && !left) return;
    try {
      const out = await api("POST", "api/entry/withdraw", { event_id: String(entry.event_id), reason });
      toast("Entry withdrawn." + csvProblem(out.csv), csvProblem(out.csv) ? "warn" : null);
      const inst = S.inst, own = inst && inst.ed.entry && inst.ed.entry.event_id === entry.event_id;
      if (sfId === S.sfId && inst && String(inst.ctx.subject_form.subject_form_id) === sfId) {
        // a form being filled in is not redrawn
        if ((inst.touched && !own) || inst.saving) { loadHistory(); P.key = null; P.data = null; loadPlot(); }
        else await selectSubjectForm(sfId, true, left);
      }
      reloadSubject();
    } catch (e) { toast(e instanceof NetError ? "The server cannot be reached; withdraw the entry when it answers again." : e.message, "error"); }
  }

  // ------------------------------------------------------------------ plot
  // One field of the form over the subject's sessions (design_docs/forms.md
  // §2). The x axis is the session number: the place of an entry among the
  // subject's entries on this form, by session time, as the server numbers
  // it (api/series). For a number field, every other subject on the same
  // template, and the mean per session number, can be drawn behind it. A
  // value is placed on the axis as a number and shown, in the readout and
  // in the table, as the text the database holds; the mean is computed by
  // the server, exactly. Nothing is interpolated: a session without a value
  // is a gap in the line. Drawn here as SVG, styled by forms.css: the page
  // loads nothing from elsewhere.
  const SVG_NS = "http://www.w3.org/2000/svg";
  function svgEl(tag, attrs, ...children) {
    const e = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "text") e.textContent = v; else e.setAttribute(k, String(v));
    }
    for (const c of children.flat()) if (c) e.appendChild(c);
    return e;
  }
  const P = { seq: 0, key: null, pending: null, data: null, error: null, observer: null, width: 0, drawn: null };
  const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
  // (title: the label, with the variable's name where two fields have that label)
  const fieldTitle = (f) => f.title + (f.units ? ` (${f.units})` : "");

  function plotField() {
    const sel = $("plot-var");
    const fields = (S.ctx && S.ctx.plot && S.ctx.plot.fields) || [];
    return sel ? fields.find((f) => f.variable === sel.value && f.kind) || null : null;
  }
  function plotChoices() {
    const on = (id) => { const b = $(id); return !!(b && b.checked && !b.disabled); };
    return { all: on("plot-all"), mean: on("plot-mean"), projects: on("plot-projects") };
  }

  function renderPlotPanel() {
    const p = clear($("plot-panel"));
    if (P.observer) { P.observer.disconnect(); P.observer = null; }
    P.seq++; P.key = null; P.pending = null; P.data = null; P.error = null;
    const plot = (S.ctx && S.ctx.plot) || { fields: [], n_projects: 0 };
    if (!plot.fields.some((f) => f.kind)) { p.hidden = true; return; }
    p.hidden = false;
    const formName = S.ctx.subject_form.form_name;
    const stored = lsGet("caraslab-forms-plot-var:" + formName, "");
    const first = plot.fields.find((f) => f.kind && f.variable === stored) || plot.fields.find((f) => f.kind === "number") || plot.fields.find((f) => f.kind);
    const sel = el("select", { id: "plot-var" }, plot.fields.map((f) => el("option", { value: f.variable, disabled: !f.kind, selected: f === first, text: fieldTitle(f) + (f.kind ? "" : " — not a number or a choice") })));
    const box = (id, key, text, title) => {
      const input = el("input", { type: "checkbox", id, checked: lsGet(key, "") === "1" });
      input.addEventListener("change", () => { lsSet(key, input.checked ? "1" : "0"); syncPlotControls(); loadPlot(); });
      return el("label", { class: "row gap", title }, input, text);
    };
    const hint = el("span", { id: "plot-hint", class: "small muted" });
    const controls = el("div", { class: "plot-controls" },
      el("label", { class: "row gap", for: "plot-var" }, "Field", sel),
      el("div", { class: "row plot-compare", id: "plot-compare", role: "group", "aria-label": "Compare with other subjects" },
        el("span", { class: "muted", text: "Compare with" }),
        box("plot-all", "caraslab-forms-plot-all", "All subjects", "Draw every other subject that uses this template behind this one"),
        box("plot-mean", "caraslab-forms-plot-mean", "Mean of subjects", "Draw the mean, per session number, of the subjects that use this template"),
        plot.n_projects > 1 ? box("plot-projects", "caraslab-forms-plot-projects", "Other projects too", "Compare with the subjects of every project that uses this template, not only this form's project") : null,
        helpLink("forms.plot.compare", null, "Help: comparing")),
      hint);
    sel.addEventListener("change", () => { lsSet("caraslab-forms-plot-var:" + formName, sel.value); syncPlotControls(); loadPlot(); });
    const values = el("details", { class: "plot-values", id: "plot-values" }, el("summary", { text: "Values" }), el("div", { class: "table-wrap", id: "plot-table" }));
    values.addEventListener("toggle", drawPlotTable);
    const card = el("details", { class: "card plot-card", id: "plot-card", open: lsGet("caraslab-forms-plot-open", "1") !== "0" },
      el("summary", { title: "Plot a field over this subject's sessions (Alt+P)" }, el("h2", { text: "Plot over sessions" })),
      controls,
      el("div", { class: "plot-head" }, el("div", { class: "plot-title", id: "plot-title" }), el("div", { class: "plot-legend", id: "plot-legend" })),
      el("div", { class: "plot-area", id: "plot-area" }),
      el("p", { class: "plot-note small muted", id: "plot-note" }),
      values,
      helpLink("forms.plot", null, "Help: plotting a field"));
    card.addEventListener("toggle", () => { lsSet("caraslab-forms-plot-open", card.open ? "1" : "0"); if (card.open) loadPlot(); });
    p.appendChild(card);
    syncPlotControls();
    // after a save the same plot is read again: keep its height meanwhile, so
    // that the entries under it do not jump
    if (P.drawn && P.drawn.sfId === S.sfId) $("plot-area").style.minHeight = P.drawn.height + "px";
    if (window.ResizeObserver) {
      P.observer = new ResizeObserver(() => {
        const a = $("plot-area"), w = a ? Math.floor(a.clientWidth) : 0;
        if (w && w !== P.width) requestAnimationFrame(drawPlot);
      });
      P.observer.observe($("plot-area"));
    }
    loadPlot();
  }

  // Subjects are compared on number fields only: choices have no mean. The
  // boxes keep what was ticked, for the next number field.
  function syncPlotControls() {
    const f = plotField(), numeric = !!f && f.kind === "number";
    const all = $("plot-all"), mean = $("plot-mean"), proj = $("plot-projects");
    all.disabled = mean.disabled = !numeric;
    if (proj) proj.disabled = !numeric || !(all.checked || mean.checked);
    $("plot-compare").hidden = !numeric;
    $("plot-hint").textContent = numeric ? "" : "A choice is plotted for this subject only; subjects are compared on number fields.";
  }

  function goToPlot() {
    if (S.view !== "enter") showView("enter");
    const card = $("plot-card");
    if (!card || $("plot-panel").hidden) { toast(S.sfId ? "This form has no number or choice field to plot." : "Choose a subject and one of its forms first."); return; }
    card.open = true;
    card.scrollIntoView({ behavior: "smooth", block: "start" });
    $("plot-var").focus({ preventScroll: true });
  }

  async function loadPlot() {
    const card = $("plot-card"), area = $("plot-area");
    if (!card || !card.open || !S.sfId) return;
    const f = plotField();
    if (!f) return;
    const c = plotChoices();
    const compare = f.kind === "number" && (c.all || c.mean) ? (c.projects ? "all" : "project") : "none";
    const key = [S.sfId, f.variable, compare].join("|");
    if (key === P.key && P.data) { drawPlot(); return; }
    if (key === P.pending) return; // already asked for
    const my = ++P.seq;
    P.pending = key;
    area.classList.add("loading"); // the last drawing stays, dimmed, until the answer is here
    try {
      if (S.online === false) throw new NetError("offline");
      const data = await api("GET", "api/series" + q({ subject_form: S.sfId, variable: f.variable, compare }));
      if (my !== P.seq) return;
      P.key = key; P.data = data; P.error = null;
    } catch (e) {
      if (my !== P.seq) return;
      P.key = null; P.data = null;
      P.error = e instanceof NetError ? "The plot is drawn from the database, and the forms server cannot be reached." : e.message;
    }
    P.pending = null;
    area.classList.remove("loading");
    area.style.minHeight = "";
    drawPlot();
  }

  const OTHER_TEXT = Symbol("other text");
  // [1, 2, 4] as "v1, v2, v4".
  const versionsText = (vs) => vs.map((v) => "v" + v).join(", ");
  // What is drawn, from the server's answer and the boxes ticked.
  function plotModel() {
    const d = P.data, f = plotField(), c = plotChoices();
    if (!d || !f || d.variable.variable !== f.variable) return null;
    const numeric = d.variable.kind === "number";
    // the options of a choice, then any stored value that is not one of them
    // (each on a line of its own while they are few; the texts of a choice that
    // became a text field are not, and share one line)
    const cats = numeric ? [] : d.variable.options.map((o) => o.value);
    const more = numeric ? [] : [...new Set(d.series.flatMap((s) => s.points.map((pt) => pt.value)).filter((v) => v != null && !cats.includes(v)))];
    if (more.length > 6) cats.push(OTHER_TEXT); else cats.push(...more);
    // a number's stored text is a plain, finite decimal; a choice's is one of cats
    const position = numeric ? (text) => Number(text) : (text) => (cats.includes(text) ? cats.indexOf(text) : cats.indexOf(OTHER_TEXT));
    const build = (s) => {
      const pts = s.points.map((pt) => ({ n: pt.session_no, y: pt.value == null ? null : position(pt.value), pt }));
      return { s, name: d.all_projects && !s.is_self ? `${s.subject_id} · ${s.project}` : s.subject_id, pts, byN: new Map(pts.map((x) => [x.n, x])) };
    };
    const own = d.series.find((s) => s.is_self);
    const self = own ? build(own) : null;
    // of the other subjects, those that have a value of this field
    const others = numeric && d.compare && c.all ? d.series.filter((s) => !s.is_self).map(build).filter((o) => o.pts.some((x) => x.y !== null)) : [];
    const mean = numeric && d.compare && c.mean ? d.mean.map((m) => ({ n: m.session_no, y: Number(m.mean), m })) : [];
    const drawn = [...(self ? self.pts : []), ...others.flatMap((o) => o.pts), ...mean];
    const ys = drawn.filter((x) => x.y !== null).map((x) => x.y);
    const option = (v) => d.variable.options.find((o) => o.value === v);
    return {
      d, f, c, numeric, cats, self, others, mean, ys,
      meanByN: new Map(mean.map((m) => [m.n, m])),
      maxN: drawn.reduce((a, x) => Math.max(a, x.n), 0),
      units: d.variable.units,
      // a value that has had two labels stands on one line under both
      catLabel: (v) => { if (v === OTHER_TEXT) return "other text"; const o = option(v); return o && o.labels ? o.labels.map((x) => `${x.label} (${versionsText(x.versions)})`).join(" / ") : o && o.label ? o.label : v; },
      twice: numeric ? [] : d.variable.options.filter((o) => o.labels),
      // a value with its unit; a choice's under the label its entry's version gave it
      shown: (text, label) => (numeric ? text + (d.variable.units ? " " + d.variable.units : "") : label && label !== text ? `${label} (${text})` : text),
    };
  }

  // Round tick values that cover [min, max]: steps of 1, 2 or 5 times a power of ten.
  function niceTicks(min, max, target) {
    if (min === max) { const pad = min === 0 ? 1 : Math.abs(min) * 0.1; min -= pad; max += pad; }
    const raw = (max - min) / Math.max(1, target);
    const mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const m = raw / mag;
    const step = (m <= 1 ? 1 : m <= 2 ? 2 : m <= 5 ? 5 : 10) * mag;
    const dec = Math.min(20, Math.max(0, -Math.floor(Math.log10(step) + 1e-9)));
    const lo = Math.floor(min / step + 1e-9) * step, hi = Math.ceil(max / step - 1e-9) * step;
    const ticks = [];
    for (let i = 0, n = Math.round((hi - lo) / step); i <= n; i++) ticks.push((lo + i * step).toFixed(dec));
    return { lo, hi, ticks: ticks.map((t) => (Number(t) === 0 ? (0).toFixed(dec) : t)) };
  }

  // The runs of consecutive sessions that have a value. A line joins the
  // points of a run and never crosses a session without one.
  function runsOf(pts) {
    const runs = [];
    let run = null, last = null;
    for (const x of pts) {
      if (x.y === null) { run = null; continue; }
      if (!run || x.n !== last + 1) { run = []; runs.push(run); }
      run.push(x); last = x.n;
    }
    return runs;
  }

  // "8 subjects"; where a subject has the template in two projects, each of
  // its two subject forms is a series of its own, and both numbers are given.
  function countText(nForms, nSubjects, other) {
    const word = other ? "other " : "";
    return nForms === nSubjects ? plural(nSubjects, word + "subject", word + "subjects") : `${nForms} ${word}subject forms of ${plural(nSubjects, "subject", "subjects")}`;
  }

  function drawPlot() {
    const area = $("plot-area");
    if (!area) return;
    const legend = clear($("plot-legend")), note = $("plot-note"), title = $("plot-title");
    const f = plotField();
    clear(area);
    note.textContent = "";
    title.textContent = f ? `${fieldTitle(f)} · ${S.ctx.subject.subject_id}` : "";
    const message = (text, cls) => area.appendChild(el("p", { class: "plot-empty" + (cls ? " " + cls : ""), text }));
    if (P.error) { message(P.error, "error"); drawPlotTable(); return; }
    const M = plotModel();
    if (!M) { drawPlotTable(); return; }
    const { d, numeric, self, others, mean } = M;
    const scope = d.all_projects ? "in all projects" : `in project ${d.project}`;
    const inMean = () => countText(d.mean_series, d.mean_subjects);
    const selfValues = self ? self.pts.filter((x) => x.y !== null).length : 0;

    // ---- legend: only when there is more than this subject to tell apart
    if (others.length || mean.length) {
      const item = (cls, text) => legend.appendChild(el("span", { class: "item" }, el("span", { class: "plot-key " + cls }), text));
      if (selfValues) item("self", `${d.subject_id} (this subject)`);
      if (mean.length) item("mean", `Mean of ${inMean()}`);
      if (others.length) item("other", countText(others.length, new Set(others.map((o) => o.s.subject_id)).size, true));
      legend.appendChild(el("span", { class: "item", text: d.all_projects ? "All projects" : `Project ${d.project}` }));
    }

    // ---- what is said under the plot
    const notes = [];
    if (!self) notes.push("This subject has no entry on this form yet.");
    else if (!selfValues) notes.push(`None of this subject's ${plural(self.pts.length, "entry has", "entries have")} a value for ${f.title}.`);
    notes.push("A session's number is its place among the subject's entries on this form, by session time. Corrected entries are drawn with their current values; withdrawn entries are not counted." + (numeric ? " A session without a value is a gap in the line." : ""));
    if (M.twice.length) notes.push(`${M.twice.map((o) => `The value ${o.value} has meant ${o.labels.map((x) => `"${x.label}" in ${versionsText(x.versions)}`).join(" and ")}`).join(". ")}: point at a dot to read what it meant for that entry.`);
    if (mean.length) notes.push(`The mean at a session number is over the subjects that have a value there (n, under the axis), rounded to ${plural(d.mean_places, "decimal", "decimals")}.`);
    if (d.compare && M.c.mean && !mean.length) notes.push("No subject has a value to take a mean of.");
    if (d.compare && M.c.all && !others.length) notes.push(`No other subject ${scope} has a value for ${f.title}.`);
    note.textContent = notes.join(" ");
    if (!M.ys.length) { message(self ? `No value of ${f.title} to plot.` : "Nothing to plot yet."); drawPlotTable(); return; }

    // ---- geometry
    const top = 12, bottom = mean.length ? 58 : 42, right = 14, inset = 12;
    const W = Math.max(300, Math.floor(area.clientWidth) || 640);
    const H = numeric ? (W < 560 ? 250 : 320) : top + bottom + Math.max(2, M.cats.length) * 44;
    P.width = Math.floor(area.clientWidth);
    const scale = numeric ? niceTicks(Math.min(...M.ys), Math.max(...M.ys), H < 300 ? 4 : 5) : null;
    const most = M.twice.length ? 44 : 20, clip = (t) => (t.length > most ? t.slice(0, most - 1) + "…" : t);
    const yLabels = numeric ? scale.ticks : M.cats.map((v) => clip(M.catLabel(v)));
    const left = Math.min(Math.round(Math.max(...yLabels.map((t) => t.length)) * 6.6 + 18), Math.round(W * 0.4));
    const x0 = left + inset, x1 = W - right - inset, y0 = top, y1 = H - bottom;
    const maxN = M.maxN, unit = maxN > 1 ? (x1 - x0) / (maxN - 1) : 0;
    const X = (n) => (maxN > 1 ? x0 + (n - 1) * unit : (x0 + x1) / 2);
    const Y = numeric
      ? (v) => y0 + ((scale.hi - v) / (scale.hi - scale.lo)) * (y1 - y0)
      : (i) => y0 + ((i + 0.5) / M.cats.length) * (y1 - y0);
    const xy = (x) => `${X(x.n).toFixed(1)} ${Y(x.y).toFixed(1)}`;
    const path = (runs) => runs.map((r) => "M" + r.map(xy).join("L")).join("");
    const r = unit === 0 || unit >= 14 ? 4 : unit >= 8 ? 3 : 2;

    const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: "img", tabindex: 0,
      "aria-label": `${fieldTitle(f)} over the sessions of ${d.subject_id}. The arrow keys read the values session by session; Values, under the plot, lists them.` });

    // ---- grid and axes (recessive)
    const grid = svgEl("g");
    yLabels.forEach((t, i) => {
      const y = Math.round(numeric ? Y(Number(scale.ticks[i])) : Y(i)) + 0.5;
      grid.appendChild(svgEl("line", { class: "plot-grid", x1: left, x2: W - right, y1: y, y2: y }));
      grid.appendChild(svgEl("text", { class: "plot-tick", x: left - 8, y, "text-anchor": "end", "dominant-baseline": "middle", text: t }));
    });
    grid.appendChild(svgEl("line", { class: "plot-axis", x1: left, x2: W - right, y1: y1 + 0.5, y2: y1 + 0.5 }));
    let every = 1;
    for (const s of [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000]) { every = s; if (unit * s >= 34 || maxN === 1) break; }
    const xTicks = [1];
    for (let n = every; n <= maxN; n += every) if (n !== 1 && (n - 1) * unit >= 22) xTicks.push(n);
    for (const n of xTicks) {
      grid.appendChild(svgEl("line", { class: "plot-axis", x1: Math.round(X(n)) + 0.5, x2: Math.round(X(n)) + 0.5, y1: y1, y2: y1 + 4 }));
      grid.appendChild(svgEl("text", { class: "plot-tick", x: X(n), y: y1 + 17, "text-anchor": "middle", text: String(n) }));
      // how many subjects the mean is of here: it changes as subjects run out of sessions
      if (mean.length) grid.appendChild(svgEl("text", { class: "plot-tick", x: X(n), y: y1 + 33, "text-anchor": "middle", text: String(M.meanByN.has(n) ? M.meanByN.get(n).m.n : 0) }));
    }
    if (mean.length) grid.appendChild(svgEl("text", { class: "plot-tick", x: left - 8, y: y1 + 33, "text-anchor": "end", text: "n" }));
    grid.appendChild(svgEl("text", { class: "plot-tick", x: (left + W - right) / 2, y: H - 6, "text-anchor": "middle", text: "Session number" }));
    svg.appendChild(grid);

    // ---- the other subjects: thin and grey; a value with no neighbour is a dot
    const gOthers = svgEl("g");
    for (const o of others) {
      const runs = runsOf(o.pts);
      o.path = svgEl("path", { class: "plot-line other", d: path(runs) });
      gOthers.appendChild(o.path);
      for (const run of runs) if (run.length === 1) gOthers.appendChild(svgEl("circle", { class: "plot-dot other", cx: X(run[0].n).toFixed(1), cy: Y(run[0].y).toFixed(1), r: 1.75 }));
    }
    svg.appendChild(gOthers);

    // ---- the mean (diamonds) and this subject (circles)
    if (mean.length) {
      const g = svgEl("g");
      g.appendChild(svgEl("path", { class: "plot-line mean", d: path(runsOf(mean)) }));
      for (const m of mean) {
        const cx = X(m.n), cy = Y(m.y), k = r + 0.5;
        g.appendChild(svgEl("path", { class: "plot-dot mean" + (r < 4 ? " small" : ""), d: `M${cx.toFixed(1)} ${(cy - k).toFixed(1)}L${(cx + k).toFixed(1)} ${cy.toFixed(1)}L${cx.toFixed(1)} ${(cy + k).toFixed(1)}L${(cx - k).toFixed(1)} ${cy.toFixed(1)}Z` }));
      }
      svg.appendChild(g);
    }
    if (self) {
      const g = svgEl("g"), runs = runsOf(self.pts);
      // a choice has no order to join its values by: dots only
      if (numeric) g.appendChild(svgEl("path", { class: "plot-line self", d: path(runs) }));
      for (const x of runs.flat()) g.appendChild(svgEl("circle", { class: "plot-dot self" + (r < 4 ? " small" : ""), cx: X(x.n).toFixed(1), cy: Y(x.y).toFixed(1), r }));
      svg.appendChild(g);
    }

    // ---- the readout: a hairline at the session nearest the pointer, and
    // what each drawn series has there
    const cross = svgEl("line", { class: "plot-cross", y1: y0, y2: y1, visibility: "hidden" });
    const hotDot = svgEl("circle", { class: "plot-dot hot", r: 3.5, visibility: "hidden" });
    const hit = svgEl("rect", { class: "plot-hit", x: left, y: 0, width: W - right - left, height: H - bottom + 20 });
    svg.appendChild(cross); svg.appendChild(hotDot); svg.appendChild(hit);
    const tip = el("div", { class: "plot-tip", hidden: true });
    area.appendChild(svg); area.appendChild(tip);
    let hot = null, at = null;
    const hide = () => { cross.setAttribute("visibility", "hidden"); hotDot.setAttribute("visibility", "hidden"); tip.hidden = true; if (hot) { hot.path.classList.remove("hot"); hot = null; } at = null; };
    const row = (cls, name, value, sub) => {
      tip.appendChild(el("div", { class: "tip-row" }, el("span", { class: "plot-key " + cls }), el("span", { class: "tip-name", text: name }), value === null ? el("span", { class: "muted", text: "no value" }) : el("strong", { text: value })));
      if (sub) tip.appendChild(el("div", { class: "tip-sub muted", text: sub }));
    };
    // N: session number; PY: the pointer's height in the plot, or null from the keyboard
    const showAt = (n, py) => {
      n = Math.min(maxN, Math.max(1, n));
      at = n;
      const cx = Math.round(X(n)) + 0.5;
      cross.setAttribute("x1", cx); cross.setAttribute("x2", cx); cross.setAttribute("visibility", "visible");
      clear(tip).appendChild(el("div", { class: "tip-head", text: `Session ${n}` }));
      if (self) {
        const x = self.byN.get(n);
        if (!x) row("self", self.name, null, `has ${plural(self.pts.length, "session", "sessions")}`);
        else {
          const when = fmtDateTime(x.pt.occurred_at);
          const own = `v${x.pt.form_version}`, asked = x.pt.asked ? "" : x.pt.value == null ? ` · the field is not on ${own}, which the entry was made on` : ` · filled in later: the field is not on ${own}`;
          row("self", self.name, x.pt.value == null ? null : M.shown(x.pt.value, x.pt.label), (x.pt.session_label === when ? when : `${when} · ${x.pt.session_label}`) + asked);
        }
      }
      const m = M.meanByN.get(n);
      if (mean.length) row("mean", "Mean", m ? M.shown(m.m.mean) : null, m ? `${m.m.n} of ${inMean()}` : "no subject has a value here");
      // of the other subjects, the one whose value here is nearest the pointer
      let near = null;
      if (py !== null) for (const o of others) { const x = o.byN.get(n); if (x && x.y !== null && (!near || Math.abs(Y(x.y) - py) < Math.abs(Y(near.x.y) - py))) near = { o, x }; }
      if (hot && (!near || near.o !== hot)) { hot.path.classList.remove("hot"); hot = null; }
      if (near) {
        hot = near.o; hot.path.classList.add("hot"); gOthers.appendChild(hot.path);
        hotDot.setAttribute("cx", X(n).toFixed(1)); hotDot.setAttribute("cy", Y(near.x.y).toFixed(1)); hotDot.setAttribute("visibility", "visible");
        row("other hot", near.o.name, M.shown(near.x.pt.value), fmtDateTime(near.x.pt.occurred_at));
      } else {
        hotDot.setAttribute("visibility", "hidden");
        if (others.length && py === null) tip.appendChild(el("div", { class: "tip-sub muted", text: "The other subjects' values are under Values." }));
      }
      tip.hidden = false;
      const tw = tip.offsetWidth, th = tip.offsetHeight, k = svg.clientWidth / W;
      const px = X(n) * k;
      tip.style.left = Math.max(0, px + 14 + tw > svg.clientWidth ? px - 14 - tw : px + 14) + "px";
      tip.style.top = Math.max(0, Math.min((py === null ? y0 : py * k) - th / 2, svg.clientHeight - th)) + "px";
    };
    const fromPointer = (e) => {
      const box = svg.getBoundingClientRect(), k = W / box.width;
      const n = maxN > 1 ? Math.round(((e.clientX - box.left) * k - x0) / unit) + 1 : 1;
      showAt(n, (e.clientY - box.top) * k);
    };
    hit.addEventListener("pointermove", fromPointer);
    hit.addEventListener("pointerdown", fromPointer);
    hit.addEventListener("pointerleave", (e) => { if (e.pointerType === "mouse") hide(); });
    svg.addEventListener("keydown", (e) => {
      const last = self && self.pts.length ? self.pts[self.pts.length - 1].n : maxN;
      const go = { ArrowLeft: (at || last + 1) - 1, ArrowRight: at === null ? last : at + 1, Home: 1, End: maxN }[e.key];
      if (go !== undefined) { e.preventDefault(); showAt(go, null); } else if (e.key === "Escape" && at !== null) { e.stopPropagation(); hide(); }
    });
    svg.addEventListener("blur", hide);
    P.drawn = { sfId: S.sfId, height: area.offsetHeight };
    drawPlotTable();
  }

  // Every value the plot draws, as text: the stored values, and the mean as
  // the server computed it. Built when Values is opened.
  function drawPlotTable() {
    const box = $("plot-table"), wrap = $("plot-values");
    if (!box || !wrap) return;
    clear(box);
    const M = P.error ? null : plotModel();
    wrap.hidden = !M || !M.ys.length;
    if (wrap.hidden || !wrap.open) return;
    const { d, self, others, mean } = M;
    const units = M.units ? ` (${M.units})` : "";
    const head = [el("th", { text: "Session" }), el("th", { text: "Session time" }), el("th", { text: "Label" }), el("th", { text: d.subject_id + units })];
    if (mean.length) head.push(el("th", { text: "Mean" + units }), el("th", { text: "Subjects in the mean" }));
    for (const o of others) head.push(el("th", { text: o.name + units }));
    const tbody = el("tbody");
    for (let n = 1; n <= M.maxN; n++) {
      const x = self ? self.byN.get(n) : null, m = M.meanByN.get(n);
      const tr = el("tr", null, el("td", { text: String(n) }), el("td", { text: x ? fmtDateTime(x.pt.occurred_at) : "" }), el("td", { text: x ? x.pt.session_label : "" }), el("td", null, !x ? "" : x.pt.value != null ? x.pt.value + (!M.numeric && x.pt.label && x.pt.label.toLowerCase() !== x.pt.value.toLowerCase() ? ` (${x.pt.label})` : "") : x.pt.asked ? "" : el("span", { class: "not-asked", text: `not on v${x.pt.form_version}` })));
      if (mean.length) { tr.appendChild(el("td", { text: m ? m.m.mean : "" })); tr.appendChild(el("td", { text: m ? String(m.m.n) : "" })); }
      for (const o of others) { const y = o.byN.get(n); tr.appendChild(el("td", { text: y && y.pt.value != null ? y.pt.value : "" })); }
      tbody.appendChild(tr);
    }
    box.appendChild(el("table", { class: "plot-table" }, el("thead", null, el("tr", null, head)), tbody));
  }

  // ------------------------------------------------------------- outbox UI
  // Discard IT. Never while it is being sent: a send in progress (in any tab)
  // holds the outbox lock, which this waits for. A send that failed leaves
  // the item, which is then discarded; one that reached the database took it
  // out of the outbox, and that is said: it is recorded, not discarded.
  async function discardItem(it) {
    if (!navigator.locks && flushing) { toast("This browser is sending the outbox right now; try again in a moment.", "warn"); return; }
    const run = () => obIfStill(it, true);
    let done;
    try { done = navigator.locks ? await navigator.locks.request("caraslab-forms-outbox", run) : await run(); }
    catch (e) { toast("Not discarded: " + e.message, "error"); return; }
    await refreshOutboxCount();
    // a refused entry whose form is still there: what was typed is only there now
    if (done && S.inst && S.inst.id === it.id) S.inst.edited = S.inst.touched;
    if (!done) toast("Not discarded: it is no longer in the outbox as shown. It was sent to the database meanwhile (it is recorded; withdraw it from the entry list if it should not stand), or another tab discarded or changed it.", "warn");
  }

  // What a refused item holds, to be read (and typed again) from the list.
  function typedText(it) {
    const p = it.payload;
    return [...Object.entries(p.values || {}).map(([k, v]) => `${k}: ${v}`), ...Object.entries(p.added || {}).map(([k, v]) => (v === null ? `clears ${k}` : `${k}: ${v}`)), p.note ? `note: ${p.note}` : it.kind === "note" ? "clears the note" : null,
      p.tags && p.tags.length ? `tags: ${p.tags.map(displayTag).join(", ")}` : null].filter(Boolean).join("; ") || "nothing";
  }
  // The entry IT goes on in another one (continueEntry): on the form that is
  // open, or in an item that waits. Then nothing else is done with it here.
  const goesOnIn = (it, items) => (S.inst && S.inst.ed.from && [S.inst.ed.from.id, ...(S.inst.ed.from.replaces || [])].includes(it.id) && S.inst.edited ? "form" : items.some((x) => (x.replaces || []).includes(it.id)) ? "item" : null);
  // Under an entry of one's own that was filled in on a version the subject's
  // form no longer uses (NOW: the one it uses): the two ways to save it. Both
  // need the server; until it answers they are shown, and wait.
  function versionChoices(it, now, items) {
    const where = goesOnIn(it, items), was = it.payload.form_version;
    if (where) return el("div", { class: "small", text: where === "form" ? "It is being continued on the form (Enter data); it leaves this list once that is saved." : "It was continued in an entry that waits here; it leaves this list once that one is saved." });
    const off = S.online === false;
    return el("div", { class: "version-choices" }, el("div", { class: "row gap" },
      el("button", { type: "button", class: "primary", disabled: off, text: `Continue on version ${now}…`, title: "Open the form of the version in use, filled in with what it still has", onclick: () => continueEntry(it) }),
      el("button", { type: "button", disabled: off, text: `Save as version ${was}`, title: "Store the entry as it was filled in, on the version it was filled in on", onclick: () => saveAsFilledIn(it) }), helpLink("forms.unsent.version")),
      off ? el("div", { class: "muted", text: "Both need the server: choose when it answers again." }) : null);
  }
  // Store the refused entry IT on the version it was filled in on: chosen on
  // purpose, and said so in what is sent (keep_form_version).
  async function saveAsFilledIn(it) {
    const inst = S.inst && S.inst.id === it.id ? S.inst : null;
    if (inst && inst.edited) { toast("The entry has been changed on its form since: choose there (Enter data).", "warn"); return; }
    if (!S.session || S.session.login !== it.login) { toast("Not sent: this page is not signed in as " + it.login + ".", "error"); return; }
    const again = await waitAgain(it, Object.assign({}, it.payload, { keep_form_version: true }));
    if (again) await sendEntry(again);
  }
  // Go on with the entry IT (refused, or imported) on the version its subject
  // form uses now: a new form, a new entry, filled in with what that version
  // still has (renderEntry). IT stays in the outbox until the new entry is in
  // the database. OPEN: the form it is on, which hands over what it shows.
  async function continueEntry(it, open) {
    if (S.online === false) { toast("Going on with the entry needs the server: choose when it answers again.", "warn"); return; }
    if (open && (open !== S.inst || open.saving)) return;
    const left = open ? null : await leaveForm();
    if (!open && !left) return;
    const id = it.payload.subject_form_id;
    let ctx, subject, was = null;
    try {
      ctx = await fetchAndKeep("api/context" + q({ subject_form: id }), "context:" + id);
      subject = await fetchAndKeep("api/subject" + q({ subject: ctx.data.subject.subject_id }), "subject:" + ctx.data.subject.subject_id);
      if (it.payload.form_version) was = await api("GET", "api/form" + q({ name: ctx.data.subject_form.form_name, version: it.payload.form_version }));
    } catch (e) { toast(e instanceof NetError ? "The server cannot be reached: choose when it answers again." : e.message, "error"); return; }
    if (open ? S.inst !== open : !(await leaveForm(left))) return;
    if (!open && goesOnIn(it, await obAll()) === "item") return;
    ++pickSeq; ++sfSeq;
    const sid = ctx.data.subject.subject_id;
    S.subject = subject.data; S.subjectAt = subject.at; S.subjectKept = false;
    S.ctx = ctx.data; S.ctxAt = ctx.at; S.ctxKept = false; S.sfId = id;
    $("subject-search").value = sid;
    lsSet("caraslab-forms-subject", sid); lsSet("caraslab-forms-sf:" + sid, id);
    showView("enter");
    renderSubject();
    const labels = was ? Object.fromEntries(fieldsOf(was.definition).map((f) => [f.variable, f.label || (was.variables[f.variable] || {}).label || f.variable])) : {};
    S.edit = { mode: "new", entry: null, bundle: S.ctx.form, from: Object.assign({}, it, { labels }) };
    renderEntry();
    renderPlotPanel();
    $("entry-panel").scrollIntoView({ block: "start" });
    refreshOutboxCount();
    await loadHistory();
  }
  function renderOutbox(items) {
    const list = clear($("outbox-list"));
    const heldMine = items.filter((i) => i.state === "held" && S.session && i.login === S.session.login);
    const send = $("btn-send-imported");
    send.hidden = !heldMine.length;
    send.textContent = `Check and send imported (${heldMine.length})…`;
    if (!items.length) { list.appendChild(el("p", { class: "ok", text: "Nothing is waiting: every entry made in this browser has been saved." })); return; }
    const tbody = el("tbody");
    for (const it of items) {
      const p = it.payload;
      const mine = S.session && it.login === S.session.login;
      let state;
      if (it.state === "attention") {
        state = el("td", { class: "error small" }, "refused: " + (it.last_error || ""), " ", helpLink("forms.unsent.refused"),
          it.conflict && mine ? el("div", null, el("button", { type: "button", class: "link", text: it.kind === "note" ? "See both notes and decide…" : "See what changed and decide…", onclick: () => (it.kind === "note" ? noteConflict(it) : correctionConflict(it)) })) : null,
          it.moved && mine ? versionChoices(it, it.moved.form_version, items) : null,
          el("div", { class: "muted", text: "What was typed: " + typedText(it) }));
      }
      else if (it.state === "held") {
        state = el("td", { class: "small" }, el("span", { class: "chip warn", text: "imported" }),
          ` ${it.imported_at ? fmtDateTime(it.imported_at) : ""}${it.imported_from ? " from " + it.imported_from : ""}; held until ${it.login} has checked it and sends it`,
          mine && goesOnIn(it, items) ? versionChoices(it, null, items) : mine ? el("div", null, el("button", { type: "button", class: "link", text: "Check and send…", onclick: () => reviewImported([it.id]) })) : null);
      } else if (it.aside) {
        state = el("td", { class: "small" }, el("span", { class: "chip warn", text: "set aside" }),
          ` the server could not store it: ${sentence(it.aside.error)} (${fmtDateTime(it.aside.at)}) It is tried again later and by Send now; the items after it are sent meanwhile.`,
          el("div", { class: "muted", text: "What was typed: " + typedText(it) }));
      } else if (behindAside(it, items)) state = el("td", { class: "small", text: `waiting for ${itemTitle(behindAside(it, items))}, an earlier item about the same entry, which was set aside` });
      else state = el("td", { class: "small", text: it.attempts ? "waiting (" + (it.last_error || "") + ")" : "waiting" });
      tbody.appendChild(el("tr", null,
        el("td", { class: "small", text: fmtDateTime(it.created_at) }),
        el("td", { text: it.kind === "entry" ? (p.supersedes ? "correction" : "entry") : "note" }),
        el("td", { text: itemTitle(it) }),
        el("td", { class: "small", text: it.login + (mine ? "" : " (sent when this login signs in)") }),
        state,
        el("td", null, el("button", { type: "button", class: "danger", onclick: async () => { if (await confirmDialog("Discard this unsent item?", "It has not reached the database. Download a copy first if you may need it.", "Discard", "forms.unsent.discard")) await discardItem(it); }, text: "Discard" }))));
    }
    list.appendChild(el("div", { class: "table-wrap" }, el("table", null,
      el("thead", null, el("tr", null, el("th", { text: "Made" }), el("th", { text: "What" }), el("th", { text: "Subject · form · session" }), el("th", { text: "Login" }), el("th", { text: "State" }), el("th", { text: "" }))), tbody)));
  }
  async function downloadOutbox(kind) {
    const items = await obAll();
    const stamp = new Date().toISOString().replace(/[:.]/g, "-");
    if (kind === "json") { download(`unsent-entries-${stamp}.json`, "application/json", JSON.stringify({ format: "caraslab-forms-outbox/1", items }, null, 1)); return; }
    const cell = (v) => { const s = v == null ? "" : String(v); return /[",\r\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s; };
    const lines = [["made", "login", "state", "kind", "subject", "form", "session label", "session time", "note", "tags", "values", "event id", "corrects"].join(",")];
    for (const it of items) {
      const p = it.payload;
      lines.push([it.created_at, it.login, it.state, it.kind, it.summary.subject_id, it.summary.form, it.summary.session_label, p.occurred_at || "", p.note || "", (p.tags || []).map(displayTag).join("; "),
        p.values ? Object.entries(Object.assign({}, p.values, p.added)).map(([k, v]) => `${k}=${v === null ? "" : v}`).join("; ") : "", p.event_id, p.supersedes || ""].map(cell).join(","));
    }
    download(`unsent-entries-${stamp}.csv`, "text/csv", "﻿" + lines.join("\r\n") + "\r\n");
  }

  // ---------------------------------------------------------------- import
  // A file made by Download (JSON) (caraslab-forms-outbox/1) can be put back
  // in an outbox, this browser's or another's. Anyone can make such a file,
  // so: every item is checked to have exactly the shape an outbox item has
  // (or it is refused, with the reason); an item whose id is in the outbox
  // already is unchanged when its content is the same and refused when it
  // differs, never written over; and what is added is held ("held"), never
  // sent, until its author, signed in, has looked at it in "Check and send"
  // (the subject form as the database describes it, beside what the file
  // says) and sends it.
  const OUTBOX_FORMAT = "caraslab-forms-outbox/1";
  const IMPORT_MAX_BYTES = 32 * 1024 * 1024;
  const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
  const STAMP_RE = /^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$/;
  const isPlain = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
  const uuidOk = (v) => typeof v === "string" && UUID_RE.test(v);
  // a time as this page writes one (Date.toISOString), and a real one
  const stampOk = (v) => typeof v === "string" && STAMP_RE.test(v) && !isNaN(Date.parse(v)) && new Date(v).toISOString() === v;
  // a correction's session time left as the server gave it (occurredText):
  // Python's isoformat of a UTC time, to the second or the microsecond
  const SERVER_STAMP_RE = /^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{6})?\+00:00$/;
  const occurredOk = (v) => stampOk(v) || (typeof v === "string" && SERVER_STAMP_RE.test(v) && !isNaN(Date.parse(v)));
  const textOrNull = (v) => v === null || typeof v === "string";
  const wholeFrom = (v, n) => Number.isSafeInteger(v) && v >= n;
  const loginOk = (v) => typeof v === "string" && v.length > 0 && new TextEncoder().encode(v).length <= 63 && !/[\u0000-\u001f\u007f]/.test(v);
  function keysProblems(obj, what, required, optional) {
    if (!isPlain(obj)) return [`${what} is not a JSON object`];
    const out = [];
    for (const k of required) if (!Object.prototype.hasOwnProperty.call(obj, k)) out.push(`${what} has no ${k}`);
    for (const k of Object.keys(obj)) if (!required.includes(k) && !optional.includes(k)) out.push(`${what} has ${JSON.stringify(k)}, which an outbox item does not have`);
    return out;
  }
  // What is wrong with IT as an outbox item, as a list of reasons ([] for nothing).
  function itemProblems(it) {
    let p = keysProblems(it, "the item", ["id", "seq", "kind", "login", "created_at", "state", "attempts", "last_error", "problems", "payload", "summary"], ["imported_at", "imported_from", "conflict", "aside", "moved", "replaces"]);
    if (p.length) return p;
    if (it.kind !== "entry" && it.kind !== "note") return [`its kind is ${JSON.stringify(it.kind)}, not entry or note`];
    if (!wholeFrom(it.seq, 1)) p.push("its seq is not a whole number more than 0");
    if (!loginOk(it.login)) p.push("its login is not a login");
    if (!stampOk(it.created_at)) p.push("created_at is not a time written as this page writes one");
    if (!["waiting", "attention", "held"].includes(it.state)) p.push(`its state is ${JSON.stringify(it.state)}, not waiting, attention or held`);
    if (!wholeFrom(it.attempts, 0)) p.push("attempts is not a whole number");
    if (!textOrNull(it.last_error)) p.push("last_error is not text");
    if (it.problems !== null && !(Array.isArray(it.problems) && it.problems.every((x) => !keysProblems(x, "", ["field", "problem"], []).length && typeof x.field === "string" && typeof x.problem === "string"))) p.push("problems is not a list of {field, problem}");
    if ("imported_at" in it && !stampOk(it.imported_at)) p.push("imported_at is not a time written as this page writes one");
    if ("imported_from" in it && !(typeof it.imported_from === "string" && it.imported_from.length <= 255)) p.push("imported_from is not a file name");
    if ("conflict" in it && !(it.kind === "note" ? noteNowOk(it.conflict) : entryNowOk(it.conflict))) p.push("conflict is not what a refused change met: the note, or the note and tags, of its entry");
    if ("aside" in it && !(!keysProblems(it.aside, "", ["at", "error"], []).length && stampOk(it.aside.at) && typeof it.aside.error === "string")) p.push("aside is not when, and what, the server answered");
    if ("moved" in it && !(it.kind === "entry" && !keysProblems(it.moved, "", ["form_version"], []).length && wholeFrom(it.moved.form_version, 1))) p.push("moved is not the version a refused entry met");
    if ("replaces" in it && !(it.kind === "entry" && Array.isArray(it.replaces) && it.replaces.length && it.replaces.every((x) => uuidOk(x) && x !== it.id))) p.push("replaces is not the entries it was continued from");
    const pl = it.payload, sm = it.summary;
    if (it.kind === "entry") {
      p = p.concat(keysProblems(pl, "its payload", ["event_id", "subject_form_id", "occurred_at", "session_label", "values", "note", "supersedes", "entered_at"], ["tags", "form_version", "keep_form_version", "added", "expect_note_value_id", "expect_tags"]),
        keysProblems(sm, "its summary", ["subject_id", "form", "project", "session_label", "version", "weight"], []));
      if (p.length) return p;
      if (!uuidOk(pl.event_id)) p.push("event_id is not an id");
      else if (it.id !== pl.event_id) p.push("its id is not the event_id of its payload");
      if (!uuidOk(pl.subject_form_id)) p.push("subject_form_id is not an id");
      if (!(pl.supersedes ? occurredOk(pl.occurred_at) : stampOk(pl.occurred_at))) p.push("occurred_at is not a time written as this page writes one");
      if (typeof pl.session_label !== "string" || !pl.session_label) p.push("session_label is not text");
      if (!isPlain(pl.values)) p.push("values is not a JSON object");
      else for (const [k, v] of Object.entries(pl.values)) {
        if (!k) p.push("a value has no variable name");
        if (typeof v !== "string") p.push(`the value of ${JSON.stringify(k)} is not text (a value travels as the text typed)`);
      }
      if (!textOrNull(pl.note)) p.push("note is not text");
      if (pl.supersedes !== null && !uuidOk(pl.supersedes)) p.push("supersedes is not an id");
      if (!stampOk(pl.entered_at)) p.push("entered_at is not a time written as this page writes one");
      if ("tags" in pl && !(Array.isArray(pl.tags) && pl.tags.every((t) => typeof t === "string" && t))) p.push("tags is not a list of tags");
      if (("expect_note_value_id" in pl) !== (pl.supersedes !== null)) p.push("a correction, and only a correction, has expect_note_value_id");
      else if (pl.supersedes !== null && !(pl.expect_note_value_id === null || wholeFrom(pl.expect_note_value_id, 1))) p.push("expect_note_value_id is not the id of a note, or null");
      if (("expect_tags" in pl) !== (pl.supersedes !== null && "tags" in pl)) p.push("a correction with tags, and only that, has expect_tags");
      else if ("expect_tags" in pl && !(Array.isArray(pl.expect_tags) && pl.expect_tags.every((t) => typeof t === "string" && t))) p.push("expect_tags is not a list of tags");
      if ("form_version" in pl && !wholeFrom(pl.form_version, 1)) p.push("form_version is not a version number");
      if ("keep_form_version" in pl && !(pl.keep_form_version === true && pl.supersedes === null && "form_version" in pl)) p.push("keep_form_version is not the choice of a new entry with its form_version");
      if ("added" in pl && !(pl.supersedes !== null && isPlain(pl.added) && Object.entries(pl.added).every(([k, v]) => k && textOrNull(v)))) p.push("added is not a correction's values of later fields, each as text or null");
      for (const k of ["subject_id", "form", "project", "session_label"]) if (typeof sm[k] !== "string") p.push(`the summary's ${k} is not text`);
      if (!wholeFrom(sm.version, 1)) p.push("the summary's version is not a version number");
      else if ("form_version" in pl && pl.form_version !== sm.version) p.push("the summary's version is not the payload's form_version");
      if (typeof sm.session_label === "string" && sm.session_label !== pl.session_label) p.push("the summary's session label is not the payload's");
      if (sm.weight !== null && !(keysProblems(sm.weight, "", ["value"], ["units"]).length === 0 && typeof sm.weight.value === "string" && (sm.weight.units === undefined || textOrNull(sm.weight.units)))) p.push("the summary's weight is not {value, units}");
    } else {
      p = p.concat(keysProblems(pl, "its payload", ["event_id", "note", "expect_value_id"], []), keysProblems(sm, "its summary", ["subject_id", "form", "session_label", "what"], []));
      if (p.length) return p;
      if (!(pl.expect_value_id === null || wholeFrom(pl.expect_value_id, 1))) p.push("expect_value_id is not the id of the note it replaces, or null");
      if (!uuidOk(pl.event_id)) p.push("event_id is not an id");
      else if (!(typeof it.id === "string" && new RegExp(`^note:${pl.event_id}:[0-9]{1,16}$`).test(it.id))) p.push("its id is not note:<the payload's event_id>:<time>");
      if (!textOrNull(pl.note)) p.push("note is not text");
      for (const k of ["subject_id", "form", "session_label"]) if (typeof sm[k] !== "string") p.push(`the summary's ${k} is not text`);
      if (sm.what !== "note") p.push("the summary does not say it is a note");
    }
    return p;
  }
  // An item's content, as compared on import: what it sends and says, not
  // where it stands in this outbox (seq, state, attempts, ...).
  function sortedKeys(v) {
    if (Array.isArray(v)) return v.map(sortedKeys);
    if (isPlain(v)) { const o = {}; for (const k of Object.keys(v).sort()) o[k] = sortedKeys(v[k]); return o; }
    return v;
  }
  const contentOf = (it) => JSON.stringify(sortedKeys({ id: it.id, kind: it.kind, login: it.login, created_at: it.created_at, payload: it.payload, summary: it.summary }));

  // Add the items CANDS ({item, content}, in order) to the outbox in one
  // transaction: each is "added", "unchanged" (that id is there with the same
  // content) or "differs" (that id is there with another content: nothing is
  // written over).
  function obImport(cands) {
    const decide = (have, add) => cands.map((c) => {
      const old = have.get(c.item.id);
      if (!old) { add(c.item); have.set(c.item.id, c.item); return "added"; }
      return contentOf(old) === c.content ? "unchanged" : "differs";
    });
    if (!OB.db) return Promise.resolve(decide(OB.mem, (it) => OB.mem.set(it.id, it)));
    return obTx("readwrite", (st) => new Promise((res) => {
      const r = st.getAll();
      r.onsuccess = () => res(decide(new Map(r.result.map((x) => [x.id, x])), (it) => st.add(it)));
    }));
  }

  async function importOutbox(file) {
    if (!file) return;
    const report = { added: [], unchanged: [], refused: [], file: null };
    let doc = null;
    if (file.size > IMPORT_MAX_BYTES) report.file = "the file is larger than 32 MB, so it is not a file this page made";
    else {
      try { doc = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer())); } catch (e) { report.file = "it is not a JSON file in UTF-8 (" + e.message + ")"; }
    }
    if (!report.file) {
      if (!isPlain(doc)) report.file = "it is not an outbox file: its top level is not a JSON object";
      else if (doc.format !== OUTBOX_FORMAT) report.file = `its format is ${JSON.stringify(doc.format === undefined ? null : doc.format)}, not ${OUTBOX_FORMAT}`;
      else if (Object.keys(doc).some((k) => k !== "format" && k !== "items")) report.file = "it has more than the format and the items of an outbox file";
      else if (!Array.isArray(doc.items)) report.file = "its items are not a list";
    }
    if (!report.file) {
      const now = new Date().toISOString(), cands = [];
      doc.items.forEach((it, i) => {
        const problems = itemProblems(it);
        const id = isPlain(it) && typeof it.id === "string" ? it.id : null;
        if (problems.length) { report.refused.push({ n: i + 1, id, why: problems.join("; ") }); return; }
        const item = { id: it.id, seq: 0, kind: it.kind, login: it.login, created_at: it.created_at, state: "held", attempts: 0, last_error: null, problems: null,
          payload: it.payload, summary: it.summary, imported_at: now, imported_from: (file.name || "").slice(0, 255) };
        if (it.replaces) item.replaces = it.replaces;
        cands.push({ n: i + 1, fileSeq: it.seq, item, content: contentOf(item) });
      });
      // in the order they were made, after everything in the outbox now
      cands.sort((a, b) => a.fileSeq - b.fileSeq || a.n - b.n);
      for (const c of cands) c.item.seq = ++seqCounter;
      let outcome;
      try { outcome = await obImport(cands); } catch (e) { report.file = "the browser did not keep the items (" + e.message + "); nothing was added"; }
      if (outcome) cands.forEach((c, i) => {
        if (outcome[i] === "added") report.added.push(c.item);
        else if (outcome[i] === "unchanged") report.unchanged.push(c.item);
        else report.refused.push({ n: c.n, id: c.item.id, why: "an item with this id is in this browser's outbox already, with other content; it is not written over" });
      });
      report.refused.sort((a, b) => a.n - b.n);
    }
    await refreshOutboxCount();
    showImportReport(file.name || "the file", report);
  }

  function showImportReport(name, r) {
    const mine = r.added.filter((i) => S.session && i.login === S.session.login);
    const others = [...new Set(r.added.filter((i) => !S.session || i.login !== S.session.login).map((i) => i.login))];
    openDialog((d, done) => {
      d.appendChild(el("h2", { text: `Import from ${name}` }));
      if (r.file) d.appendChild(el("p", { class: "alert error", text: "Nothing was imported: " + r.file + "." }));
      else {
        d.appendChild(el("table", { class: "import-counts" }, el("tbody", null,
          el("tr", null, el("th", { text: "Added" }), el("td", { text: `${r.added.length}${r.added.length ? ", held until their author has checked them and sends them" : ""}` })),
          el("tr", null, el("th", { text: "Unchanged" }), el("td", { text: `${r.unchanged.length}${r.unchanged.length ? ", in this browser already as they are in the file" : ""}` })),
          el("tr", null, el("th", { text: "Refused" }), el("td", { text: String(r.refused.length) })))));
        if (r.refused.length) {
          d.appendChild(el("h3", { text: "Refused" }));
          d.appendChild(el("ul", { class: "import-refused" }, r.refused.slice(0, 200).map((x) => el("li", null, el("strong", { text: `Item ${x.n}` }), x.id ? el("span", { class: "mono", text: ` ${x.id}` }) : null, `: ${x.why}.`)),
            r.refused.length > 200 ? el("li", { class: "muted", text: `and ${r.refused.length - 200} more` }) : null));
        }
        if (others.length) d.appendChild(el("p", { class: "muted", text: `Imported entries of ${others.join(", ")} wait for ${others.length === 1 ? "that login" : "those logins"} to sign in here, check them and send them.` }));
      }
      const actions = el("div", { class: "actions" });
      if (mine.length) actions.appendChild(el("button", { type: "button", class: "primary", text: `Check and send yours (${mine.length})…`, onclick: () => { done(true); reviewImported(mine.map((i) => i.id)); } }));
      const close = el("button", { type: "button", class: mine.length ? null : "primary", text: "Close", onclick: () => done(false) });
      actions.appendChild(close);
      d.appendChild(actions);
      setTimeout(() => close.focus(), 0);
    }, "forms.unsent.import");
  }

  // Check and send imported items of the signed-in login (IDS, or all of
  // them): each entry is shown with its subject form as the database
  // describes it now, beside what the file says. One that does not match --
  // another subject, a subject form that does not exist, another version of
  // the template -- stays held. What the author sends goes the usual way.
  async function reviewImported(ids) {
    if (!S.session || S.session.offline || S.online === false) { toast("Checking and sending imported entries needs the server, and your sign-in.", "error"); return; }
    const login = S.session.login;
    const items = (await obAll()).filter((i) => i.state === "held" && i.login === login && (!ids || ids.includes(i.id)));
    if (!items.length) { toast("No imported entry of yours is waiting.", "warn"); return; }
    const forms = new Map();
    for (const sf of new Set(items.filter((i) => i.kind === "entry").map((i) => i.payload.subject_form_id))) {
      try { forms.set(sf, await api("GET", "api/context" + q({ subject_form: sf }))); } catch (e) {
        if (e instanceof NetError) { toast("The server cannot be reached; check and send the imported entries when it answers.", "error"); return; }
        if (e instanceof ApiError && e.status === 404) forms.set(sf, null); else { toast(e.message, "error"); return; }
      }
    }
    const all = await obAll();
    const rows = items.map((it) => {
      const holds = [], shown = [];
      let moved = null; // the version in use, when the entry was filled in on another one and its author has not chosen
      if (it.kind === "entry") {
        const c = forms.get(it.payload.subject_form_id), p = it.payload, sm = it.summary;
        if (!c) holds.push("its subject form does not exist in the database");
        else {
          const sf = c.subject_form;
          if (sm.subject_id !== sf.subject_id) holds.push(`the file says subject ${sm.subject_id}; the database says this subject form is ${sf.subject_id}'s`);
          if (goesOnIn(it, all)) holds.push("it was continued in another entry, and leaves the list once that one is saved");
          else if ("form_version" in p && p.form_version !== sf.form_version) { if (p.keep_form_version) shown.push(`To be saved as version ${p.form_version}, as chosen; the subject's form uses version ${sf.form_version}.`); else moved = sf.form_version; }
          shown.push(`Subject ${sf.subject_id} · ${sf.form_label} (${sf.form_name}) · project ${sf.project}` + (sm.form !== sf.form_label || sm.project !== sf.project ? ` (the file says: ${sm.form} · project ${sm.project})` : ""));
        }
        const labels = c && (!("form_version" in p) || p.form_version === c.form.version) ? Object.fromEntries(fieldsOf(c.form.definition).map((f) => [f.variable, f.label || (c.form.variables[f.variable] || {}).label || f.variable])) : {};
        shown.push(`${p.supersedes ? "Correction of entry " + p.supersedes : "New entry"} · session ${fmtDateTime(p.occurred_at)} (${p.occurred_at}) · label ${p.session_label}`);
        const vals = Object.entries(Object.assign({}, p.values, p.added)).map(([k, v]) => [k, v === null ? "(cleared)" : v]);
        shown.push(vals.length ? vals.map(([k, v]) => `${labels[k] || k}: ${v}`).join("; ") : "no values");
        if (p.note) shown.push("Note: " + p.note);
        if (p.tags) shown.push("Tags: " + (p.tags.map(displayTag).join(", ") || "none chosen"));
      } else {
        shown.push(`Note of entry ${it.payload.event_id} (the file says: ${it.summary.subject_id} · ${it.summary.form} · ${it.summary.session_label}; the entry is named by its id only)`);
        shown.push(it.payload.note ? "New note: " + it.payload.note : "Clears the note");
      }
      shown.push(`Made ${fmtDateTime(it.created_at)}, as ${it.login}; imported ${it.imported_at ? fmtDateTime(it.imported_at) : ""}${it.imported_from ? " from " + it.imported_from : ""}`);
      return { it, holds, shown, moved: holds.length ? null : moved, keep: false };
    });
    const sendable = () => rows.filter((r) => !r.holds.length && (!r.moved || r.keep));
    const sent = await openDialog((d, done) => {
      d.appendChild(el("h2", { text: "Check and send imported entries" }));
      d.appendChild(el("p", { class: "muted", text: `These came from a file, and are sent as ${login} only when you send them here. Check each one: the subject form is as the database describes it now. Anything that does not match stays held; discard it on the Unsent tab, or enter it again by hand.` }));
      d.appendChild(el("div", { class: "review-list" }, rows.map((r) => el("div", { class: "review-item" + (r.holds.length ? " held" : "") },
        r.shown.map((t, i) => el("div", { class: i === 0 ? "title" : "small", text: t })),
        r.holds.map((h) => el("div", { class: "alert error", text: "Stays held: " + h + "." })),
        // filled in on a version the subject's form no longer uses: its author chooses
        r.moved ? el("div", { class: "alert" }, el("div", { text: `It was filled in on version ${r.it.payload.form_version} of the template, and the subject's form now uses version ${r.moved}. Stays held until you choose:` }),
          el("div", { class: "row gap" }, el("button", { type: "button", text: `Continue on version ${r.moved}…`, onclick: () => done(r) }),
            el("label", { class: "row gap" }, el("input", { type: "checkbox", onchange: (e) => { r.keep = e.target.checked; count(); } }), `Save as version ${r.it.payload.form_version}`))) : null))));
      const go = el("button", { type: "button", class: "primary", onclick: () => done(true) });
      const count = () => { const n = sendable().length; go.disabled = !n; go.textContent = n ? `Send ${n}` : "Nothing can be sent"; };
      count();
      d.appendChild(el("div", { class: "actions" }, go, el("button", { type: "button", text: "Cancel", onclick: () => done(false) })));
      setTimeout(() => (sendable().length ? go : d.querySelector("button:not([disabled])")).focus(), 0);
    }, "forms.unsent.import");
    if (sent && sent.it) { await continueEntry(sent.it); return; }
    if (sent !== true) return;
    if (!S.session || S.session.login !== login) { toast("Not sent: this page is no longer signed in as " + login + ".", "error"); return; }
    // only what was checked, as it was checked
    const now = new Map((await obAll()).map((i) => [i.id, i]));
    const released = new Set();
    for (const r of sendable()) {
      const cur = now.get(r.it.id);
      if (!cur || cur.state !== "held" || cur.login !== login || contentOf(cur) !== contentOf(r.it)) continue;
      cur.state = "waiting";
      if (r.keep) cur.payload.keep_form_version = true;
      await obPut(cur);
      released.add(cur.id);
    }
    await flush();
    const left = (await obAll()).filter((i) => released.has(i.id));
    const refused = left.filter((i) => i.state === "attention").length, waiting = left.filter((i) => i.state === "waiting").length;
    const sentNow = released.size - left.length;
    toast(`${sentNow} of ${released.size} sent${refused ? `, ${refused} refused by the database (see the Unsent tab)` : ""}${waiting ? `, ${waiting} waiting for the server` : ""}.`, refused ? "error" : waiting ? "warn" : null);
    if (sentNow) reloadSubject();
  }

  function chooseImport() {
    if (!S.session) return;
    if (S.view !== "outbox") showView("outbox");
    const input = $("import-file");
    input.value = "";
    input.click();
  }

  // ------------------------------------------------------------- templates
  let templatesSeq = 0;
  async function loadTemplates() {
    const p = $("template-list"), epoch = S.epoch, my = ++templatesSeq;
    if (S.builder) { clear(p); return; }
    let forms;
    try { forms = (await api("GET", "api/forms")).forms; } catch (e) { if (my === templatesSeq) clear(p).appendChild(el("div", { class: "card", text: e instanceof NetError ? "The templates are listed, built and published while the server can be reached." : e.message })); return; }
    // read for a login that has gone, or asked for again since: the later answer draws the list
    if (epoch !== S.epoch || my !== templatesSeq) return;
    clear(p);
    S.templates = forms;
    const card = el("div", { class: "card" });
    card.appendChild(helpLink("forms.templates", "card-help"));
    card.appendChild(el("div", { class: "row between gap" }, el("h2", { text: "Form templates" }), el("button", { type: "button", class: "primary", onclick: () => openBuilder(null), text: "New template" })));
    card.appendChild(el("p", { class: "muted" }, "A template is used for any subject in any project. Editing one publishes a new version; subjects keep the version they use until you move them (Versions). ",
      helpLink("forms.templates.versions", null, "Help: versions"), " · ", helpLink("forms.templates.retire", null, "Help: retiring a template")));
    if (!forms.length) card.appendChild(el("p", { text: "There are no templates yet." }));
    else {
      const tbody = el("tbody");
      for (const f of forms) tbody.appendChild(el("tr", null,
        el("td", null, el("strong", { text: f.label }), el("div", { class: "small muted", text: f.name })),
        el("td", { text: f.latest_version ? "v" + f.latest_version : "—" }),
        el("td", { text: String(f.n_subject_forms) }), el("td", { text: String(f.n_entries) }),
        el("td", null, f.retired_at ? el("span", { class: "chip", text: "retired" }) : null),
        el("td", null, el("div", { class: "row gap" },
          !f.retired_at ? el("button", { type: "button", onclick: () => openBuilder(f.name), text: "Edit" }) : null,
          el("button", { type: "button", onclick: () => openBuilder(f.name, true), text: "Copy" }),
          f.latest_version ? el("button", { type: "button", title: "The template's versions, and which subject is on which", onclick: () => openVersions(f.name), text: "Versions" }) : null,
          el("button", { type: "button", class: "link", onclick: () => retireTemplate(f), text: f.retired_at ? "Use again" : "Retire" })))));
      card.appendChild(el("div", { class: "table-wrap" }, el("table", null, el("thead", null, el("tr", null, el("th", { text: "Template" }), el("th", { text: "Version" }), el("th", { text: "Subjects" }), el("th", { text: "Entries" }), el("th", { text: "" }), el("th", { text: "" }))), tbody)));
    }
    p.appendChild(card);
    p.appendChild(tagListCard());
  }
  function loadTemplatesIfShown() { if (S.view === "templates" && !S.builder) loadTemplates(); }
  async function retireTemplate(f) {
    try { await api("POST", "api/form/retire", { name: f.name, retired: !f.retired_at }); loadTemplates(); } catch (e) { toast(e.message, "error"); }
  }

  // What a template being built holds, as it would be published: an edit
  // taken back, or a space at an end, is no change.
  const builderText = (b) => JSON.stringify([canonicalName(b.name), b.label.trim(), b.description, b.note.trim(), cleanDefinition(b.def)]);
  // Whether the builder holds something that is not published (b.opened: what
  // it held when it was opened, or was last published).
  function builderUnsaved() { return !!S.builder && builderText(S.builder) !== S.builder.opened; }
  async function openBuilder(name, copy) {
    const epoch = S.epoch, left = await leaveBuilder();
    if (!left) return;
    let b = { isNew: true, name: "", label: "", description: "", note: "", def: { format: 1, header: DEFAULT_HEADER.map((h) => ({ ...h })), sections: [{ title: "", fields: [{ widget: "number", variable: "", label: "", required: false }] }] }, variables: {}, version: null };
    if (name) {
      try {
        const bundle = await api("GET", "api/form" + q({ name }));
        b = { isNew: !!copy, name: copy ? "" : bundle.form.name, label: copy ? bundle.form.label + " (copy)" : bundle.form.label, description: bundle.form.description || "", note: "", def: JSON.parse(JSON.stringify(bundle.definition)), variables: bundle.variables, version: copy ? null : bundle.version, was: copy ? null : { label: bundle.form.label, description: bundle.form.description || "" } };
      } catch (e) { toast(e.message, "error"); return; }
    }
    if (!b.def.header) b.def.header = [];
    if (!b.def.tags) b.def.tags = [];
    if (epoch !== S.epoch || !(await leaveBuilder(left)) || epoch !== S.epoch) return;
    b.opened = builderText(b);
    S.builder = b;
    S.versions = null;
    clear($("form-versions")).hidden = true;
    $("template-list").hidden = true;
    renderBuilder();
    paintHelp();
  }
  async function closeBuilder() { if (!(await leaveBuilder())) return; S.builder = null; $("builder").hidden = true; $("template-list").hidden = false; loadTemplates(); paintHelp(); }

  const validateLater = debounce(validateBuilder, 450);
  // What the draft B changes of the template itself, not of its version.
  function labelChanges(b) {
    if (!b.was) return [];
    return [b.label.trim() && b.label.trim() !== b.was.label ? `The template's label changes from ${b.was.label} to ${b.label.trim()}.` : null,
      b.description !== b.was.description ? "The template's description changes." : null].filter(Boolean).map((message) => ({ message }));
  }
  // The problems of the draft B and what it changes of the version it was
  // opened at, as the server says: {problems: [text], changes, checked}.
  async function checkBuilder(b) {
    const local = localBuilderProblems(b);
    try {
      const out = await api("POST", "api/form/validate", Object.assign({ definition: cleanDefinition(b.def) }, b.isNew ? {} : { name: b.name, base_version: b.version }));
      return { problems: local.concat(out.problems.map((p) => `${p.path}: ${p.problem}`)), changes: out.changes, checked: true };
    } catch (e) { return { problems: local.concat(e instanceof NetError ? "(the server cannot be reached to check the template)" : e.message), changes: null, checked: false }; }
  }
  let validateSeq = 0;
  async function validateBuilder() {
    const b = S.builder, my = ++validateSeq;
    if (!b || !$("builder-problems")) return;
    const { problems, changes } = await checkBuilder(b);
    const box = $("builder-problems");
    if (my !== validateSeq || S.builder !== b || !box) return;
    clear(box);
    if (!problems.length) box.appendChild(el("p", { class: "ok", text: "No problems: the template can be published." }));
    else box.appendChild(el("ul", { class: "problems" }, problems.map((p) => el("li", { text: p }))));
    if (!b.isNew && changes) {
      box.appendChild(el("h3", null, `Changes from v${b.version} `, helpLink("forms.templates.changing", null, "Help: changing a form")));
      box.appendChild(el("div", { id: "builder-changes" }, changesList(changes.concat(labelChanges(b)), "None: publishing stores no new version.")));
    }
    const pub = $("btn-publish");
    if (pub) pub.disabled = problems.length > 0;
  }
  // lab.fn_canonical_variable's spelling: A-Z to lower case, runs of ASCII white space to one
  // space, ends trimmed. Nothing outside ASCII is folded (toLowerCase and \s would turn a
  // pasted no-break space or U+0130 into ASCII): the database refuses such a name.
  function canonicalName(s) {
    return asciiLower(s).replace(/[ \t\n\r\f\v]+/g, " ")
      .replace(/^ | $/g, "");
  }
  function localBuilderProblems(b) {
    const out = [];
    if (b.isNew) {
      const n = canonicalName(b.name);
      if (!/^[a-z][a-z0-9_-]*( [a-z0-9_-]+)*$/.test(n) || n.length > 63) out.push("Name: words of the ASCII letters a-z, digits, _ or -, separated by single spaces, starting with a letter (e.g. daily check)");
      if (S.templates.some((t) => t.name === n)) out.push(`Name: a template named "${n}" already exists; edit it instead`);
    }
    return out;
  }
  // The definition as stored: empty optional keys left out, names canonical.
  function cleanDefinition(def) {
    const out = { format: 1 };
    if (def.header && def.header.length) out.header = def.header.map((h) => {
      if (h.item) return { item: h.item };
      const x = { variable: canonicalName(h.variable), source: h.source || "subject" };
      if (h.label && h.label.trim()) x.label = h.label.trim();
      return x;
    });
    out.sections = def.sections.map((s) => {
      const sec = {};
      if (s.title && s.title.trim()) sec.title = s.title.trim();
      sec.fields = s.fields.map((f) => {
        if (f.widget === "heading" || f.widget === "instruction") return { widget: f.widget, text: f.text || "" };
        const x = { widget: f.widget, variable: canonicalName(f.variable) };
        if (f.label && f.label.trim()) x.label = f.label.trim();
        if ((f.widget === "number" || f.widget === "integer") && f.units && f.units.trim()) x.units = f.units.trim();
        if (f.required) x.required = true;
        if ((f.widget === "number" || f.widget === "integer") && f.min != null && String(f.min).trim() !== "") x.min = String(f.min).trim();
        if ((f.widget === "number" || f.widget === "integer") && f.max != null && String(f.max).trim() !== "") x.max = String(f.max).trim();
        if (f.widget === "choice") x.options = (f.options || []).map((o) => (o.label && o.label.trim() && o.label.trim() !== o.value ? { value: o.value, label: o.label.trim() } : { value: o.value }));
        if (f.help && f.help.trim()) x.help = f.help.trim();
        if (f.show_previous) x.show_previous = true;
        if ((f.widget === "number" || f.widget === "integer") && f.body_weight) x.body_weight = true;
        return x;
      });
      return sec;
    });
    // the tags every entry is given: left out when there are none, so that
    // a template without tags is the definition it always was
    if (def.tags && def.tags.length) out.tags = def.tags.slice().sort();
    return out;
  }

  function renderBuilder() {
    const b = S.builder, root = clear($("builder"));
    root.hidden = false;
    const changed = () => { validateLater(); renderPreview(); };
    const meta = el("div", { class: "card" });
    meta.appendChild(el("div", { class: "row between gap" },
      el("h2", { text: b.isNew ? "New template" : `Edit template: ${b.label} (v${b.version} → v${b.version + 1})` }),
      el("button", { type: "button", onclick: closeBuilder, text: "Close" })));
    const nameIn = el("input", { value: b.name, disabled: !b.isNew, placeholder: "daily check", spellcheck: "false" });
    nameIn.addEventListener("input", () => { b.name = nameIn.value; changed(); });
    const labelIn = el("input", { value: b.label, placeholder: "Daily check" });
    labelIn.addEventListener("input", () => { b.label = labelIn.value; changed(); });
    const descIn = el("textarea", { rows: 2 });
    descIn.value = b.description;
    descIn.addEventListener("input", () => { b.description = descIn.value; validateLater(); });
    meta.appendChild(el("div", { class: "two-col" },
      el("label", null, "Name (never changes)", nameIn, el("span", { class: "small muted", text: "Lower case words, e.g. post-op check" })),
      el("label", null, "Label (what people see)", labelIn)));
    meta.appendChild(el("label", null, "Description", descIn));
    meta.appendChild(helpLink("forms.templates.build", null, "Help: building a template"));
    root.appendChild(meta);

    const cols = el("div", { class: "two-col" });
    const editor = el("div");
    editor.appendChild(headerEditor(b, changed));
    editor.appendChild(tagsEditor(b, changed));
    b.def.sections.forEach((sec, si) => editor.appendChild(sectionEditor(b, sec, si, changed)));
    editor.appendChild(el("button", { type: "button", onclick: () => { b.def.sections.push({ title: "", fields: [] }); renderBuilder(); }, text: "+ Section" }));
    const side = el("div");
    side.appendChild(el("div", { class: "card" }, el("h2", { text: "Checks" }), el("div", { id: "builder-problems" }, el("p", { class: "muted", text: "Checking…" }))));
    const noteIn = el("input", { placeholder: "What changed (optional)", value: b.note });
    noteIn.addEventListener("input", () => { b.note = noteIn.value; });
    const pub = el("button", { type: "button", class: "primary", id: "btn-publish", text: "Publish (Ctrl+S)", disabled: true });
    pub.addEventListener("click", publishTemplate);
    side.appendChild(el("div", { class: "card" }, el("label", null, "Version note", noteIn), el("div", { class: "actions" }, pub, helpLink("forms.templates.publish", null, "Help: publishing"))));
    side.appendChild(el("div", { class: "card" }, el("h2", { text: "Preview" }), el("div", { id: "builder-preview", class: "preview" })));
    cols.appendChild(editor); cols.appendChild(side);
    root.appendChild(cols);
    S.saveAction = () => { if (!pub.disabled) publishTemplate(); };
    renderPreview();
    validateBuilder();
  }

  function moveItem(arr, i, d) { const j = i + d; if (j < 0 || j >= arr.length) return false; [arr[i], arr[j]] = [arr[j], arr[i]]; return true; }

  function headerEditor(b, changed) {
    const card = el("div", { class: "card" });
    card.appendChild(el("h2", { text: "Top of the form" }));
    card.appendChild(el("p", { class: "small muted", text: "What the person filling in the form sees first. A variable is shown with its current value on the subject or the project, or its value in the subject's previous entry on this form." }));
    b.def.header.forEach((h, i) => {
      const row = el("div", { class: "row gap builder-field" });
      if (h.item) {
        const sel = el("select", null, Object.entries(INFO_ITEMS).map(([k, v]) => el("option", { value: k, selected: k === h.item, text: v })));
        sel.addEventListener("change", () => { h.item = sel.value; changed(); });
        row.appendChild(el("span", { class: "chip", text: "info" })); row.appendChild(sel);
      } else {
        const src = el("select", null, [["subject", "on the subject"], ["project", "on the project"], ["previous_entry", "in the previous entry"]].map(([k, v]) => el("option", { value: k, selected: k === h.source, text: v })));
        src.addEventListener("change", () => { h.source = src.value; changed(); });
        const lab = el("input", { placeholder: "label (optional)", value: h.label || "" });
        lab.addEventListener("input", () => { h.label = lab.value; changed(); });
        row.appendChild(el("span", { class: "chip", text: "variable" }));
        row.appendChild(variableInput(h, b, changed, null));
        row.appendChild(src); row.appendChild(lab);
      }
      row.appendChild(el("button", { type: "button", class: "icon-btn", title: "Up", onclick: () => { if (moveItem(b.def.header, i, -1)) { renderBuilder(); } }, text: "↑" }));
      row.appendChild(el("button", { type: "button", class: "icon-btn", title: "Down", onclick: () => { if (moveItem(b.def.header, i, 1)) { renderBuilder(); } }, text: "↓" }));
      row.appendChild(el("button", { type: "button", class: "icon-btn danger", title: "Remove", onclick: () => { b.def.header.splice(i, 1); renderBuilder(); }, text: "✕" }));
      card.appendChild(row);
    });
    card.appendChild(el("div", { class: "actions" },
      el("button", { type: "button", onclick: () => { const used = new Set(b.def.header.map((h) => h.item)); const next = Object.keys(INFO_ITEMS).find((k) => !used.has(k)) || "project"; b.def.header.push({ item: next }); renderBuilder(); }, text: "+ Info item" }),
      el("button", { type: "button", onclick: () => { b.def.header.push({ variable: "", source: "subject" }); renderBuilder(); }, text: "+ Variable" })));
    return card;
  }

  function sectionEditor(b, sec, si, changed) {
    const card = el("div", { class: "card builder-section" });
    const title = el("input", { value: sec.title || "", placeholder: `Section ${si + 1} title (optional)` });
    title.addEventListener("input", () => { sec.title = title.value; changed(); });
    card.appendChild(el("div", { class: "row gap" }, el("strong", { text: `Section ${si + 1}` }), el("div", { class: "grow" }, title),
      el("button", { type: "button", class: "icon-btn", title: "Up", onclick: () => { if (moveItem(b.def.sections, si, -1)) renderBuilder(); }, text: "↑" }),
      el("button", { type: "button", class: "icon-btn", title: "Down", onclick: () => { if (moveItem(b.def.sections, si, 1)) renderBuilder(); }, text: "↓" }),
      el("button", { type: "button", class: "icon-btn danger", title: "Remove section", onclick: () => { if (b.def.sections.length > 1) { b.def.sections.splice(si, 1); renderBuilder(); } }, text: "✕" })));
    sec.fields.forEach((f, fi) => card.appendChild(fieldEditor(b, sec, f, fi, changed)));
    card.appendChild(el("div", { class: "actions" },
      el("button", { type: "button", onclick: () => { sec.fields.push({ widget: "number", variable: "", label: "" }); renderBuilder(); }, text: "+ Field" }),
      el("button", { type: "button", onclick: () => { sec.fields.push({ widget: "instruction", text: "" }); renderBuilder(); }, text: "+ Instruction" })));
    return card;
  }

  function fieldEditor(b, sec, f, fi, changed) {
    const box = el("div", { class: "builder-field" });
    const widget = el("select", null, Object.entries(WIDGET_LABELS).map(([k, v]) => el("option", { value: k, selected: k === f.widget, text: v })));
    widget.addEventListener("change", () => { f.widget = widget.value; if (f.widget === "choice" && !f.options) f.options = [{ value: "" }]; renderBuilder(); });
    const ctrls = el("div", { class: "row gap" }, widget, el("span", { class: "grow" }),
      el("button", { type: "button", class: "icon-btn", title: "Up", onclick: () => { if (moveItem(sec.fields, fi, -1)) renderBuilder(); }, text: "↑" }),
      el("button", { type: "button", class: "icon-btn", title: "Down", onclick: () => { if (moveItem(sec.fields, fi, 1)) renderBuilder(); }, text: "↓" }),
      el("button", { type: "button", class: "icon-btn danger", title: "Remove field", onclick: () => { sec.fields.splice(fi, 1); renderBuilder(); }, text: "✕" }));
    box.appendChild(ctrls);
    if (f.widget === "heading" || f.widget === "instruction") {
      const t = el(f.widget === "heading" ? "input" : "textarea", { placeholder: f.widget === "heading" ? "Heading" : "Instruction shown to the person filling in the form" });
      t.value = f.text || "";
      t.addEventListener("input", () => { f.text = t.value; changed(); });
      box.appendChild(t);
      if (f.widget === "instruction") box.appendChild(el("div", { class: "var-info", text: "Markdown: **bold**, *italic*, `code`, [text](https://...), # heading, - list, 1. numbered list" }));
      return box;
    }
    const grid = el("div", { class: "grid" });
    const info = el("div", { class: "var-info" });
    const showInfo = () => {
      const v = b.variables[canonicalName(f.variable)], numeric = f.widget === "number" || f.widget === "integer";
      info.textContent = !f.variable ? "" : v ? `existing variable: ${v.value_type}${v.units ? ", " + v.units : ""}${v.retired_at ? " (retired)" : ""}`
        + (numeric && v.units && !(f.units || "").trim() ? `. The units box is empty, so the field shows the variable's units, ${v.units}` : "") : "new variable: defined when the template is published";
    };
    // (SHOWINFO again once the database has said which variables there are: a
    // name typed, not picked, may be one of them)
    grid.appendChild(el("label", null, "Variable (stored under)", variableInput(f, b, () => { showInfo(); changed(); }, f, showInfo)));
    const lab = el("input", { value: f.label || "", placeholder: "label (optional)" });
    lab.addEventListener("input", () => { f.label = lab.value; changed(); });
    grid.appendChild(el("label", null, "Label", lab));
    if (f.widget === "number" || f.widget === "integer") {
      for (const [key, ph] of [["units", "e.g. um, g"], ["min", "minimum"], ["max", "maximum"]]) {
        const inp = el("input", { value: f[key] || "", placeholder: ph, spellcheck: "false" });
        inp.addEventListener("input", () => { f[key] = inp.value; showInfo(); changed(); });
        grid.appendChild(el("label", null, key === "units" ? "Units" : key === "min" ? "Min" : "Max", inp));
      }
    }
    box.appendChild(grid);
    box.appendChild(info); showInfo();
    if (f.widget === "choice") {
      const ta = el("textarea", { rows: 3, placeholder: "One option per line: value, or value | label" });
      ta.value = (f.options || []).map((o) => (o.label && o.label !== o.value ? `${o.value} | ${o.label}` : o.value)).join("\n");
      ta.addEventListener("input", () => {
        f.options = ta.value.split("\n").map((l) => l.trim()).filter(Boolean).map((l) => { const i = l.indexOf("|"); return i < 0 ? { value: l } : { value: l.slice(0, i).trim(), label: l.slice(i + 1).trim() }; });
        changed();
      });
      box.appendChild(el("label", null, "Options", ta));
    }
    const help = el("input", { value: f.help || "", placeholder: "help text (optional)", title: "**bold**, *italic*, `code` and [text](https://...) work here" });
    help.addEventListener("input", () => { f.help = help.value; changed(); });
    box.appendChild(el("label", null, "Help", help));
    const req = el("input", { type: "checkbox", checked: !!f.required });
    req.addEventListener("change", () => { f.required = req.checked; changed(); });
    const prev = el("input", { type: "checkbox", checked: !!f.show_previous });
    prev.addEventListener("change", () => { f.show_previous = prev.checked; changed(); });
    let weight = null;
    if (f.widget === "number" || f.widget === "integer") {
      // one field of a template is the body weight: marking one unmarks the others
      weight = el("input", { type: "checkbox", checked: !!f.body_weight });
      weight.addEventListener("change", () => {
        if (weight.checked) for (const s2 of b.def.sections) for (const g of s2.fields) if (g !== f) delete g.body_weight;
        if (weight.checked) f.body_weight = true; else delete f.body_weight;
        renderBuilder();
      });
    }
    box.appendChild(el("div", { class: "row gap" }, el("label", { class: "row gap" }, req, "Required"), el("label", { class: "row gap" }, prev, "Show the previous entry's value"),
      weight ? el("label", { class: "row gap", title: "The subject's card turns orange below 85% of its baseline weight and red at 80% or lower. Units g." }, weight, "Body weight (compared with the baseline)") : null));
    return box;
  }

  // A variable name input with suggestions from the database.
  function variableInput(target, b, changed, field, known) {
    const wrap = el("div", { class: "suggest grow" });
    const inp = el("input", { value: target.variable || "", placeholder: "variable name, e.g. probe depth", spellcheck: "false", autocomplete: "off" });
    const list = el("ul", { class: "results", hidden: true });
    let seq = 0;
    const lookup = debounce(async () => {
      const my = ++seq;
      let rows = [];
      try { rows = (await api("GET", "api/variables" + q({ q: inp.value.trim() }))).variables; } catch (e) { return; }
      if (my !== seq) return;
      for (const r of rows) b.variables[r.name] = r;
      if (known) known();
      clear(list);
      for (const r of rows.slice(0, 12)) list.appendChild(el("li", { onmousedown: (e) => {
        e.preventDefault(); inp.value = r.name; target.variable = r.name;
        if (field && r.units && (field.widget === "number" || field.widget === "integer")) field.units = r.units;
        if (field && !field.label) field.label = r.label !== r.name ? r.label : "";
        if (field && r.value_type === "text" && (field.widget === "number" || field.widget === "integer")) field.widget = "text";
        list.hidden = true; renderBuilder();
      } }, el("strong", { text: r.name }), " ", el("span", { class: "muted small", text: `${r.value_type}${r.units ? ", " + r.units : ""}${r.retired_at ? ", retired" : ""} · ${r.label}` })));
      list.hidden = !rows.length || document.activeElement !== inp;
    }, 250);
    inp.addEventListener("input", () => { target.variable = inp.value; changed(); lookup(); });
    inp.addEventListener("focus", lookup);
    inp.addEventListener("blur", () => { setTimeout(() => { list.hidden = true; }, 150); });
    wrap.appendChild(inp); wrap.appendChild(list);
    return wrap;
  }

  function renderPreview() {
    const box = $("builder-preview");
    if (box) previewInto(box, cleanDefinition(S.builder.def), S.builder.label, S.builder.variables);
  }
  // Draw the form of the definition DEF in BOX as it is filled in, for reading only.
  function previewInto(box, def, title, variables) {
    clear(box);
    box.appendChild(el("h3", { text: title || "(no label)" }));
    if (def.header) box.appendChild(el("div", { class: "header-card" }, def.header.map((h) => el("div", { class: "header-item" },
      el("div", { class: "k", text: h.item ? INFO_ITEMS[h.item] || h.item : (h.label || h.variable || "(variable)") + (h.source === "previous_entry" ? " (previous entry)" : h.source === "project" ? " (project)" : "") }),
      el("div", { class: "v muted", text: "…" })))));
    box.appendChild(el("div", { class: "fields form-section" },
      fieldBox(2, el("span", { class: "flabel", text: "Session date and time" }), el("input", { type: "datetime-local" })),
      fieldBox(2, el("span", { class: "flabel", text: "Session label" }), el("input", { type: "text" }))));
    let n = 0;
    for (const sec of def.sections) {
      const grid = el("div", { class: "fields" });
      box.appendChild(el("section", { class: "form-section" }, sec.title ? el("h3", { text: sec.title }) : null, grid));
      for (const f of sec.fields) {
        if (f.widget === "heading") { grid.appendChild(headingLine(f.text)); continue; }
        if (f.widget === "instruction") { grid.appendChild(instructionBox(f.text)); continue; }
        const ctl = fieldControl(f, "pv-" + (n++), variables);
        const v = variables[f.variable] || {};
        const text = (f.label || v.label || f.variable || "(field)") + (ctl.units ? ` (${ctl.units})` : "");
        grid.appendChild(fieldBox(fieldSpan(f, text), el("span", { class: "flabel" }, text, f.required ? el("span", { class: "req", text: "*" }) : null), ctl.input, helpLine(f.help)));
      }
    }
    box.appendChild(el("div", { class: "fields form-section" },
      fieldBox("full", el("span", { class: "flabel", text: "Tags" }), el("div", { class: "tag-row" }, el("span", { class: "tag-chips" }, (def.tags || []).map((t) => tagChip(t, "locked"))), el("input", { type: "text", class: "tag-input grow", placeholder: "Choose a tag" }))),
      fieldBox("full", el("span", { class: "flabel", text: "Note" }), el("textarea", { rows: 2 }))));
  }

  // Publish the draft. What the database marks among its changes is asked
  // about first. The publication names the version the draft was opened at:
  // when someone has published another since, nothing is written and the
  // person decides (templateConflict).
  async function publishTemplate() {
    const b = S.builder;
    if (!b || b.publishing || $("dialog").open) return;
    b.publishing = true;
    try {
      const { problems, changes, checked } = await checkBuilder(b);
      if (S.builder !== b) return;
      if (problems.length) { toast(checked ? "The template has problems; see Checks." : problems[problems.length - 1], "error"); validateBuilder(); return; }
      const asks = changes.filter((c) => c.asks);
      if (asks.length) {
        const go = await openDialog((d, done) => {
          d.appendChild(el("h2", { text: `Publish version ${b.version + 1} with this change?` }));
          d.appendChild(changesList(asks, ""));
          const back = el("button", { type: "button", class: "primary", text: "Go back to the template", onclick: () => done(false) });
          d.appendChild(el("div", { class: "actions" }, back, el("button", { type: "button", text: "Publish it as it is", onclick: () => done(true) })));
          setTimeout(() => back.focus(), 0);
        }, "forms.templates.changing");
        if (go !== true || S.builder !== b) return;
      }
      const text = builderText(b), note = b.note.trim();
      const body = { name: b.isNew ? canonicalName(b.name) : b.name, definition: cleanDefinition(b.def), note: note || null, expect_version: b.isNew ? 0 : b.version };
      // the label and the description are the template's, not the version's:
      // sent when they were changed here, so that one changed elsewhere stays
      if (!b.was || (b.label.trim() && b.label.trim() !== b.was.label)) { body.label = b.label.trim() || null; if (b.was) body.expect_label = b.was.label; }
      if (!b.was || b.description !== b.was.description) { body.description = b.description; if (b.was) body.expect_description = b.was.description; }
      const out = await api("POST", "api/form/publish", body);
      const other = [out.label_changed ? "label" : null, out.description_changed ? "description" : null].filter(Boolean).join(" and ");
      if (out.is_new) toast(`Published ${out.name} version ${out.version}.`);
      else toast((other ? `Saved the ${other} of ${out.name}. The fields are unchanged, so it stays at version ${out.version}.` : `Nothing changed: ${out.name} stays at version ${out.version}.`)
        + (note ? " The version note was not kept: a note is kept with a new version only." : ""), note ? "warn" : null);
      b.opened = text;
      if (S.builder === b) {
        S.builder = null;
        clear($("builder")).hidden = true;
        // the subjects stay on their versions: who is on which, and the move, are shown at once
        if (out.is_new && out.on_older_versions) openVersions(out.name, out.version);
        else { $("template-list").hidden = false; loadTemplates(); paintHelp(); }
      }
      if (S.subject) reloadSubject();
    } catch (e) {
      if (e.data && e.data.code === "form_changed" && S.builder === b) {
        if (b.isNew) {
          toast(e.message + " Choose another name, or edit that one.", "error");
          try { S.templates = (await api("GET", "api/forms")).forms; } catch (e2) { /* the message says it */ }
        } else { await templateConflict(b, e.data); return; }
      } else if (e.data && e.data.code === "CLB02") toast("The template has problems; see Checks.", "error");
      else toast(e instanceof NetError ? "The server cannot be reached; publish when it answers again." : e.message, "error");
      validateBuilder();
    } finally { b.publishing = false; }
  }

  // The draft B was made from a version that is not the newest any more (or
  // the template's label or description was changed since). Nothing was
  // published. The draft stays; the person sees what the other one changed,
  // and either goes on from the newer version (the draft is then compared with
  // it, so what it would undo is in the list of changes) or opens that one.
  async function templateConflict(b, data) {
    const now = data.now, who = now.created_by_name || now.created_login, newer = data.changed.includes("version");
    const other = [data.changed.includes("label") ? `the label (now ${now.label})` : null, data.changed.includes("description") ? "the description" : null].filter(Boolean).join(" and ");
    const choice = await openDialog((d, done) => {
      d.appendChild(el("h2", { text: "The template was changed meanwhile" }));
      d.appendChild(el("p", { text: (newer ? `${who || "Someone"} published version ${now.version}${now.created_at ? " on " + fmtDateTime(now.created_at) : ""}, after you opened version ${b.version}${now.note ? `, with the note "${now.note}"` : ""}.` : "")
        + (other ? ` Someone changed ${other} after you opened the template.` : "") + " Nothing was published, and your draft is still here." }));
      if (newer) { d.appendChild(el("h3", { text: `What version ${now.version} changed` })); d.appendChild(changesList(data.changes, "Nothing in the fields.")); }
      const go = el("button", { type: "button", class: "primary", text: newer ? `Go on from version ${now.version}` : "Go on with my draft", onclick: () => done("on") });
      d.appendChild(el("div", { class: "actions" }, go,
        newer ? el("button", { type: "button", text: `Open version ${now.version} instead`, onclick: () => done("open") }) : null,
        el("button", { type: "button", text: "Decide later", onclick: () => done(null) })));
      d.appendChild(el("p", { class: "small muted", text: newer ? `Going on keeps your draft and compares it with version ${now.version}: what it would undo of these changes is then listed under Checks. Put back by hand what should stay, then publish.` : "Going on keeps your draft; publishing it then replaces what was changed." }));
      setTimeout(() => go.focus(), 0);
    }, "forms.templates.publish");
    if (S.builder !== b) return;
    if (choice === "open") { openBuilder(b.name); return; }
    if (choice === "on") {
      if (b.label.trim() === b.was.label) b.label = now.label;
      if (b.description === b.was.description) b.description = now.description || "";
      b.was = { label: now.label, description: now.description || "" };
      b.version = now.version;
      renderBuilder();
    } else validateBuilder();
  }

  // ------------------------------------------------- versions of a template
  // One template's versions (what each changed, its note, who published it,
  // the form as it was), and which subject is on which: the subject forms of
  // every project, ticked and moved together to any version. A move needs the
  // server; it is one transaction, and each form names the version shown here,
  // so that when someone moved one of them meanwhile none is moved. JUST is
  // the version published a moment ago.
  async function openVersions(name, just) {
    S.versions = { name, just: just || null, data: null, ticked: new Set(), to: null, problem: null };
    $("template-list").hidden = true;
    clear($("form-versions")).hidden = false;
    paintHelp();
    await loadVersions();
  }
  function closeVersions() {
    S.versions = null;
    clear($("form-versions")).hidden = true;
    $("template-list").hidden = false;
    loadTemplates();
    paintHelp();
  }
  async function loadVersions() {
    const v = S.versions, box = $("form-versions");
    if (!v) return;
    let data;
    try { data = await api("GET", "api/form/usage" + q({ name: v.name })); } catch (e) {
      if (S.versions !== v) return;
      if (v.data) { toast(e instanceof NetError ? "The server cannot be reached; what is shown is as it was read before." : e.message, "error"); return; }
      clear(box).appendChild(el("div", { class: "card" }, el("p", { text: e instanceof NetError ? "The versions are listed, and subjects moved, while the server can be reached." : e.message }), el("button", { type: "button", onclick: closeVersions, text: "Back to the templates" })));
      return;
    }
    if (S.versions !== v) return;
    v.data = data;
    const ids = new Set(data.subject_forms.map((r) => String(r.subject_form_id)));
    for (const id of v.ticked) if (!ids.has(id)) v.ticked.delete(id);
    renderVersions();
  }
  function renderVersions() {
    const v = S.versions, box = clear($("form-versions")), { form, versions, subject_forms: rows } = v.data;
    const latest = versions.length ? versions[versions.length - 1].version : 0;
    const top = el("div", { class: "card" });
    top.appendChild(helpLink("forms.templates.versions", "card-help"));
    top.appendChild(el("div", { class: "row between gap" }, el("h2", { text: `Versions of ${form.label}` }), el("button", { type: "button", onclick: closeVersions, text: "Back to the templates" })));
    top.appendChild(el("div", { class: "table-wrap" }, el("table", { id: "versions-table" },
      el("thead", null, el("tr", null, ["Version", "Published", "By", "Version note", "Subjects on it", "Entries", ""].map((t) => el("th", { text: t })))),
      el("tbody", null, versions.slice().reverse().map((r) => el("tr", null,
        el("td", null, el("strong", { text: "v" + r.version })), el("td", { class: "small", text: fmtDateTime(r.created_at) }), el("td", { class: "small", text: r.created_by_name || r.created_login || "" }),
        el("td", { class: "note-cell", text: r.note || "" }), el("td", { text: String(r.n_in_use) }), el("td", { text: String(r.n_entries) }),
        el("td", null, el("div", { class: "row gap row-actions" }, el("button", { type: "button", onclick: () => showVersion(r.version), text: "Show" }),
          r.version > 1 ? el("button", { type: "button", onclick: () => showChanges(r.version - 1, r.version), text: "What changed" }) : null))))))));
    top.appendChild(el("p", { class: "small muted" }, "What each version's fields and codes meant is also in the codebook beside the CSV files. ", helpLink("forms.csv.codebook", null, "Help: the codebook")));
    box.appendChild(top);

    const card = el("div", { class: "card" });
    card.appendChild(helpLink("forms.templates.moved", "card-help"));
    card.appendChild(el("h2", { text: "Versions in use" }));
    const older = rows.filter((r) => !r.retired_at && r.form_version < latest);
    if (v.just) card.appendChild(el("div", { class: "alert" + (older.length ? "" : " ok"), text: older.length ? `Version ${v.just} is published. ${older.length === 1 ? "1 subject form still uses" : older.length + " subject forms still use"} an older version, and new entries on ${older.length === 1 ? "it are" : "them are"} made on that one until you move ${older.length === 1 ? "it" : "them"}.` : `Version ${v.just} is published, and every subject form in use is on it.` }));
    card.appendChild(el("p", { class: "muted", text: "New entries of a subject are made on the version shown here. Tick the subjects to move (a project's box ticks all of its forms in use), choose any version, an earlier one too, and press Move. Entries already made keep the version they were made on." }));
    if (v.problem) card.appendChild(el("div", { class: "alert error", text: v.problem }));
    if (!rows.length) { card.appendChild(el("p", { text: "No subject has this form yet." })); box.appendChild(card); return; }
    const to = el("select", { "aria-label": "Version to move to" }, versions.slice().reverse().map((r) => el("option", { value: String(r.version), text: `version ${r.version}${r.version === latest ? " (newest)" : ""}` })));
    to.value = String(v.to || latest);
    to.addEventListener("change", () => { v.to = Number(to.value); sync(); });
    const move = el("button", { type: "button", class: "primary", id: "btn-move", onclick: moveTicked });
    card.appendChild(el("div", { class: "row gap" }, el("span", { text: "Move the ticked to" }), to, move));
    const boxes = new Map(), projects = new Map();
    const tbody = el("tbody");
    for (const r of rows) {
      const pid = String(r.project_id), id = String(r.subject_form_id);
      if (!projects.has(pid)) {
        const all = el("input", { type: "checkbox", "aria-label": `All of project ${r.project}` });
        const mine = rows.filter((x) => String(x.project_id) === pid), live = mine.filter((x) => !x.retired_at);
        const counts = new Map();
        for (const x of live) counts.set(x.form_version, (counts.get(x.form_version) || 0) + 1);
        all.disabled = !live.length;
        all.addEventListener("change", () => { for (const x of live) if (all.checked) v.ticked.add(String(x.subject_form_id)); else v.ticked.delete(String(x.subject_form_id)); sync(); });
        projects.set(pid, { all, ids: live.map((x) => String(x.subject_form_id)) });
        tbody.appendChild(el("tr", { class: "project-row" }, el("td", null, all), el("td", { colspan: 4 }, badgeImg(r.project_badge, r.project), el("strong", { text: r.project }), " ",
          el("span", { class: "muted small", text: [...counts].sort((a, b) => a[0] - b[0]).map(([ver, n]) => `${n} on v${ver}`).join(", ") || "none in use" }))));
      }
      const tick = el("input", { type: "checkbox", "aria-label": r.subject_id });
      tick.addEventListener("change", () => { if (tick.checked) v.ticked.add(id); else v.ticked.delete(id); sync(); });
      boxes.set(id, tick);
      tbody.appendChild(el("tr", null, el("td", null, tick), el("td", null, r.subject_id, " ", r.retired_at ? el("span", { class: "chip", text: "retired" }) : null, r.is_endpointed ? el("span", { class: "chip warn", text: "endpoint" }) : null),
        el("td", { text: "v" + r.form_version }), el("td", { text: String(r.n_entries) }), el("td", { class: "small", text: r.last_entry_at ? fmtDateTime(r.last_entry_at) : "" })));
    }
    // what a move would change: the ticked forms that are not on that version
    const sync = () => {
      for (const [id, t] of boxes) t.checked = v.ticked.has(id);
      for (const { all, ids } of projects.values()) { const n = ids.filter((id) => v.ticked.has(id)).length; all.checked = n > 0 && n === ids.length; all.indeterminate = n > 0 && n < ids.length; }
      const n = movesOf(v).length;
      move.disabled = !n;
      move.textContent = n ? `Move ${plural(n, "form", "forms")}…` : "Move…";
    };
    card.appendChild(el("div", { class: "table-wrap" }, el("table", { id: "usage-table" }, el("thead", null, el("tr", null, el("th"), el("th", { text: "Subject" }), el("th", { text: "Version" }), el("th", { text: "Entries" }), el("th", { text: "Last entry" }))), tbody)));
    box.appendChild(card);
    sync();
  }
  // The ticked subject forms of V that are not on the version chosen already.
  function movesOf(v) {
    const { versions, subject_forms: rows } = v.data, to = v.to || versions[versions.length - 1].version;
    return rows.filter((r) => v.ticked.has(String(r.subject_form_id)) && r.form_version !== to);
  }
  async function moveTicked() {
    const v = S.versions, rows = movesOf(v), to = v.to || v.data.versions[v.data.versions.length - 1].version;
    if (!rows.length) return;
    const from = [...new Set(rows.map((r) => r.form_version))].sort((a, b) => a - b);
    let changes;
    try { changes = await Promise.all(from.map((x) => changesBetween(v.name, x, to))); } catch (e) { toast(e instanceof NetError ? "The server cannot be reached; move the subjects when it answers again." : e.message, "error"); return; }
    if (S.versions !== v) return;
    const yes = await openDialog((d, done) => {
      d.appendChild(el("h2", { text: `Move ${plural(rows.length, "form", "forms")} to version ${to}?` }));
      d.appendChild(el("p", { text: `New entries of ${rows.slice(0, 12).map((r) => `${r.subject_id} (v${r.form_version})`).join(", ")}${rows.length > 12 ? ` and ${rows.length - 12} more` : ""} will use version ${to}. Entries already made keep the version they were made on.` }));
      from.forEach((x, i) => { d.appendChild(el("h3", { text: `What changes from version ${x} to version ${to}` })); d.appendChild(changesList(changes[i], "Nothing.")); });
      d.appendChild(el("p", { class: "small muted", text: "An entry on one of these forms that is still unsent in a browser was filled in on the version before: when it is sent, its author is asked which version to save it on." }));
      const ok = el("button", { type: "button", class: "primary", text: "Move", onclick: () => done(true) });
      d.appendChild(el("div", { class: "actions" }, ok, el("button", { type: "button", text: "Cancel", onclick: () => done(false) })));
      setTimeout(() => ok.focus(), 0);
    }, "forms.templates.moved");
    if (yes !== true || S.versions !== v) return;
    v.problem = null;
    try {
      const out = await api("POST", "api/subject-form/move", { form_name: v.name, form_version: to, subject_forms: rows.map((r) => ({ subject_form_id: String(r.subject_form_id), expect_form_version: r.form_version })) });
      v.ticked.clear(); v.just = null;
      toast(`${plural(out.moved, "form", "forms")} moved to version ${to}.`);
    } catch (e) {
      toast(e instanceof NetError ? "The server cannot be reached; nothing is known to have been moved. Look at the list when it answers again." : e.message, "error");
      if (e.data && e.data.code === "version_changed") v.problem = e.message + " The list shows the versions in use now, and your ticks: press Move again if they should still be moved.";
    }
    if (S.versions === v) await loadVersions();
    if (S.subject) versionMoved();
  }
  async function showVersion(n) {
    let bundle;
    try { bundle = await api("GET", "api/form" + q({ name: S.versions.name, version: n })); } catch (e) { toast(e instanceof NetError ? "The server cannot be reached." : e.message, "error"); return; }
    const box = el("div", { class: "preview version-preview" });
    previewInto(box, bundle.definition, bundle.form.label, bundle.variables);
    for (const x of box.querySelectorAll("input, select, textarea, button")) x.disabled = true;
    await infoDialog(`${bundle.form.label}, version ${n}`, box, "forms.templates.versions");
  }
  async function showChanges(from, to) {
    let rows;
    try { rows = await changesBetween(S.versions.name, from, to); } catch (e) { toast(e instanceof NetError ? "The server cannot be reached." : e.message, "error"); return; }
    await infoDialog(`What version ${to} changed of version ${from}`, changesList(rows, "Nothing."), "forms.templates.versions");
  }

  // ----------------------------------------------------------------- colony
  // The breeding colony and the IACUC protocols (forms.md §2.4): breeder
  // pairs, litters, protocols with the approved number of each species, and
  // which protocol each subject is on. It needs the server (no outbox): a
  // change is written at once, as the member's login, or not at all. A
  // change of a record names the record as this page read it (every editable
  // column as the text the server gave); when it is not so any more, the
  // server writes nothing and says so, and the page reads it again. "Expired"
  // and the numbers per species are the database's (lab.fn_protocol_expired,
  // lab.protocol_usage); nothing is computed here. Every text is put on the
  // page with textContent. While the database says that the colony is entered
  // in the master log (entered_in, lab.colony_entry) the tab shows the records
  // and offers no change of them; the approved numbers, which the log does not
  // have, stay editable. The database refuses the rest whatever the page does.
  const COLONY_FIELDS = {
    pair: { title: "breeder pair", key: ["pair_code", "Pair code"], fields: [
      ["dam_subject_id", "Dam (subject id)", "text"], ["sire_subject_id", "Sire (subject id)", "text"],
      ["arrived_on", "Set up on", "date"], ["retired_on", "Retired on (empty while it breeds)", "date"], ["notes", "Notes", "area"]] },
    litter: { title: "litter", key: ["litter_id", "Litter id"], fields: [
      ["pair_code", "Pair", "pair"], ["litter_number", "Litter number of the pair (1, 2, …)", "whole"], ["born_on", "Born on", "date"],
      ["n_pups", "Pups, as the breeding record counts them", "whole"], ["scheduled_wean_on", "Wean planned on", "date"],
      ["claimed_by", "Claimed by", "person"], ["notes", "Notes", "area"]] },
    protocol: { title: "protocol", key: ["code", "Protocol code"], fields: [
      ["title", "Title", "text"], ["description", "Description", "area"], ["approved_on", "Approved on", "date"],
      ["expires_on", "Expires on (the last day it is in force)", "date"]] },
  };
  // CO.addLitter: a litter dialog to open once the colony is read, asked for
  // by the address "#colony/add-litter" or "#colony/add-litter/<pair code>"
  // (the dashboard's links); the pair code, "" for none, null for no dialog.
  const CO = { data: null, full: false, filter: "", addLitter: null };
  function colonyHash() {
    const m = /^#colony(?:\/(add-litter)(?:\/(.*))?)?$/.exec(location.hash);
    if (!m) return false;
    if (m[1]) {
      try { CO.addLitter = decodeURIComponent(m[2] || ""); } catch (e) { CO.addLitter = ""; }
      history.replaceState(null, "", "#colony");   // a reload does not ask again
    }
    return true;
  }
  async function loadColony() {
    const box = clear($("colony-body")), epoch = S.epoch;
    let data;
    try { data = await api("GET", "api/colony"); } catch (e) {
      if (epoch !== S.epoch) return;
      box.appendChild(el("div", { class: "card", text: e instanceof NetError ? "The colony is read and changed while the server can be reached; nothing about it is kept in this browser." : e.message }));
      return;
    }
    if (epoch !== S.epoch) return; // read for a login that has gone
    CO.data = data;
    paintColony();
    if (CO.addLitter !== null && !$("dialog").open) {
      const pair = CO.addLitter;
      CO.addLitter = null;
      if (colonyOpen()) colonyLitter(pair);
    }
  }
  const colonyOpen = () => !!(S.session && S.session.can_write && CO.data.entered_in === "database");
  const speciesName = (code) => { const sp = CO.data && CO.data.species.find((x) => x.code === code); return code == null ? "no species recorded" : sp ? sp.common_name : code; };
  const personName = (id) => { const pp = CO.data && CO.data.people.find((x) => x.person_id === id); return id == null ? "" : pp ? pp.full_name : id; };
  function protocolChip(p) {
    if (!p) return null;
    if (p.is_expired === true) return el("span", { class: "chip warn", text: "expired", title: "lab.fn_protocol_expired: past " + p.expires_on });
    if (p.expires_on == null) return el("span", { class: "chip", text: "no expiry recorded" });
    return el("span", { class: "chip ok", text: "in force", title: "In force through " + p.expires_on });
  }
  function usageLine(u) {
    const over = u.n_remaining != null && u.n_remaining < 0;
    return el("div", { class: "small" }, speciesName(u.species_code) + ": ",
      u.approved_n == null ? `${u.n_ever_assigned} assigned, no approved number` : `${u.n_ever_assigned} of ${u.approved_n} assigned`,
      ` · ${u.n_current_alive} alive on it now`,
      over ? el("span", { class: "chip warn", text: `over by ${-u.n_remaining}` }) : null,
      u.approved_n == null && u.n_ever_assigned > 0 ? el("span", { class: "chip warn", text: "no approved number" }) : null,
      u.limit_note ? el("span", { class: "muted", text: ` (${u.limit_note})` }) : null);
  }
  function colonyTable(heads, rows, cells) {
    if (!rows.length) return el("p", { class: "muted", text: "None." });
    return el("div", { class: "table-wrap" }, el("table", null,
      el("thead", null, el("tr", null, heads.map((h) => el("th", { text: h })))),
      el("tbody", null, rows.map((r) => el("tr", null, cells(r).map((c) => el("td", null, c)))))));
  }
  const rowButtons = (...bs) => el("div", { class: "row row-actions" }, bs.filter(Boolean));
  function paintColony() {
    const d = CO.data, box = clear($("colony-body"));
    const limits = S.session && S.session.can_write, write = colonyOpen();
    const words = CO.filter.toLowerCase().split(/\s+/).filter(Boolean);
    const hit = (...t) => { const s = t.filter((x) => x != null).join(" ").toLowerCase(); return words.every((w) => s.includes(w)); };
    const search = el("input", { type: "search", class: "grow", placeholder: "Filter by code, subject, pair, litter, note…", value: CO.filter, "aria-label": "Filter the colony" });
    search.addEventListener("input", debounce(() => { CO.filter = search.value; paintColony(); const s2 = $("colony-filter"); if (s2) { s2.focus(); s2.setSelectionRange(s2.value.length, s2.value.length); } }, 250));
    search.id = "colony-filter";
    box.appendChild(el("div", { class: "card row gap" }, search,
      el("button", { type: "button", text: "Reload", title: "Read the colony again", onclick: loadColony })));
    if (d.entered_in !== "database") box.appendChild(el("p", { class: "card warn", id: "colony-notice", text: "Colony records are entered in the master log until cut-over; this page shows what was copied from it. Approved numbers are entered here." }));
    if (d.entered_in !== "database") box.appendChild(el("p", { class: "small beside" }, helpLink("transition.members", null, "Help: the master log during the transition")));
    if (!limits) box.appendChild(el("p", { class: "warn", text: "Your login may read the colony but not change it." }));

    // protocols
    const usage = (code) => d.usage.filter((u) => u.protocol_code === code);
    box.appendChild(el("div", { class: "card" },
      el("div", { class: "row gap" }, el("h2", { class: "grow", text: "IACUC protocols" }), helpLink("forms.colony.protocols"),
        write ? el("button", { type: "button", text: "Add protocol…", onclick: () => colonyRecord("protocol", null) }) : null),
      el("p", { class: "muted small", text: "“Expired” is the database’s answer (in force through the expiry date, by the lab’s calendar); the numbers per species are lab.protocol_usage’s." }),
      colonyTable(["Code", "Title", "Approved", "Expires", "Status", "Use per species", ""], d.protocols.filter((p) => hit(p.code, p.title, p.description)), (p) => [
        el("strong", { text: p.code }), p.title || "", p.approved_on || "—", p.expires_on || "—", protocolChip(p),
        usage(p.code).length ? usage(p.code).map(usageLine) : el("span", { class: "muted small", text: "no approved number, no animal" }),
        limits ? rowButtons(write ? el("button", { type: "button", text: "Edit…", onclick: () => colonyRecord("protocol", p) }) : null,
          el("button", { type: "button", text: "Approved numbers…", onclick: () => colonyLimit(p) })) : ""])));

    // assignments
    const asg = d.assignments.filter((a) => (CO.full || a.is_current) && hit(a.subject_id, a.protocol_code, a.note, a.withdrawal_reason));
    const full = el("input", { type: "checkbox", checked: CO.full, onchange: (e) => { CO.full = e.target.checked; paintColony(); } });
    const protByCode = new Map(d.protocols.map((p) => [p.code, p]));
    box.appendChild(el("div", { class: "card" },
      el("div", { class: "row gap" }, el("h2", { class: "grow", text: "Animals on protocols" }), helpLink("forms.colony.assignments"),
        el("label", { class: "row gap" }, full, "Full assignment log"),
        write ? el("button", { type: "button", text: "Assign a protocol…", onclick: () => colonyAssign(null) }) : null),
      el("p", { class: "muted small", text: CO.full ? "Every assignment, earlier and withdrawn ones too." : "Each subject’s protocol now: its latest assignment that is not withdrawn. Moving an animal to another protocol is a new assignment; one entered in error is withdrawn, with the reason." }),
      colonyTable(["Subject", "Protocol", "Assigned on", "Note", "Entered", "State", ""], asg, (a) => [
        el("span", null, a.subject_id, a.is_endpointed ? el("span", { class: "chip", text: "endpointed" }) : null),
        el("span", null, a.protocol_code, " ", a.is_current && protByCode.get(a.protocol_code) && protByCode.get(a.protocol_code).is_expired ? protocolChip(protByCode.get(a.protocol_code)) : null),
        a.assigned_on || el("span", { class: "muted", text: "not recorded" }), a.note || "",
        `${fmtDateTime(a.assigned_at)} ${a.assigned_by_name || a.assigned_login || ""}`,
        a.is_withdrawn ? el("span", { class: "chip warn", text: "withdrawn", title: `${fmtDateTime(a.withdrawn_at)} ${a.withdrawn_login || ""}: ${a.withdrawal_reason || ""}` })
          : el("span", { class: a.is_current ? "chip ok" : "chip", text: a.is_current ? "current" : "earlier" }),
        write && !a.is_withdrawn ? rowButtons(
          a.is_current ? el("button", { type: "button", text: "Move…", title: "Assign this subject another protocol", onclick: () => colonyAssign(a.subject_id) }) : null,
          el("button", { type: "button", text: "Withdraw…", title: "It was entered in error", onclick: () => colonyWithdraw(a) })) : ""])));

    // pairs
    const litOf = (code) => d.litters.filter((l) => l.pair_code === code);
    box.appendChild(el("div", { class: "card" },
      el("div", { class: "row gap" }, el("h2", { class: "grow", text: "Breeder pairs" }), helpLink("forms.colony.pairs"),
        write ? el("button", { type: "button", text: "Add pair…", onclick: () => colonyRecord("pair", null) }) : null),
      colonyTable(["Pair", "Dam", "Sire", "Set up", "Retired", "Litters", "Notes", ""], d.pairs.filter((p) => hit(p.pair_code, p.dam_subject_id, p.sire_subject_id, p.notes)), (p) => [
        el("strong", { text: p.pair_code }), p.dam_subject_id || "—", p.sire_subject_id || "—", p.arrived_on || "—",
        p.retired_on ? el("span", { class: "chip", text: "retired " + p.retired_on }) : el("span", { class: "chip ok", text: "breeding" }),
        String(litOf(p.pair_code).length), el("span", { class: "note-cell", text: p.notes || "" }),
        write ? rowButtons(p.retired_on ? null : el("button", { type: "button", text: "Add litter…", title: "Record a litter of this pair", onclick: () => colonyLitter(p.pair_code) }),
          el("button", { type: "button", text: "Edit…", onclick: () => colonyRecord("pair", p) })) : ""])));

    // litters
    box.appendChild(el("div", { class: "card" },
      el("div", { class: "row gap" }, el("h2", { class: "grow", text: "Litters" }), helpLink("forms.colony.litters"),
        write ? el("button", { type: "button", text: "Add litter…", onclick: () => colonyLitter("") }) : null),
      el("p", { class: "muted small", text: "Pups as the breeding record counts them; births filed are the active birth events naming the litter. The wean date is the one planned, not a wean that happened." }),
      colonyTable(["Litter", "Pair", "No.", "Born", "Pups", "Births filed", "Wean planned", "Claimed by", "Notes", ""], d.litters.filter((l) => hit(l.litter_id, l.pair_code, l.notes)), (l) => [
        el("strong", { text: l.litter_id }), l.pair_code || "—", l.litter_number || "—", l.born_on || "—", l.n_pups == null ? "—" : l.n_pups,
        String(l.births), l.scheduled_wean_on || "—", personName(l.claimed_by), el("span", { class: "note-cell", text: l.notes || "" }),
        write ? rowButtons(el("button", { type: "button", text: "Add pups…", title: "Register pups of this litter as subjects, with their births", onclick: () => colonyPups(l) }),
          el("button", { type: "button", text: "Edit…", onclick: () => colonyRecord("litter", l) })) : ""])));
  }

  // A form in the dialog: FIELDS [name, label, kind]; SAVE(values) resolves
  // to true when done, or throws (the message is shown, the dialog stays).
  // MORE(box, inputs), when given, adds to the form below the fields.
  const colonyClosed = (e) => e instanceof ApiError && e.data.code === "CLB11";
  function colonyForm(title, intro, fields, row, save, more, topic) {
    return openDialog((dlg, done) => {
      // the dialog element is reused by every dialog: what this one listens
      // to is on a box of its own, which goes with it
      const d = dlg.appendChild(el("div"));
      d.appendChild(el("h2", { text: title }));
      if (intro) d.appendChild(el("p", { class: "muted small", text: intro }));
      const inputs = {};
      for (const [name, label, kind, opts] of fields) {
        let inp;
        const v = row && row[name] != null ? String(row[name]) : "";
        if (kind === "area") { inp = el("textarea", { rows: 3 }); inp.value = v; }
        else if (kind === "select") {
          inp = el("select", null, (opts || []).map(([val, text]) => el("option", { value: val, text })));
          inp.value = v;
        } else if (kind === "fixed") { inp = el("input", { type: "text", readonly: true }); inp.value = v; }
        else { inp = el("input", { type: kind === "date" ? "date" : "text", inputmode: kind === "whole" ? "numeric" : null, autocomplete: "off", spellcheck: "false" }); inp.value = v; }
        inputs[name] = inp;
        d.appendChild(el("label", null, label, inp));
      }
      if (more) more(d, inputs);
      const msg = el("p", { class: "error", hidden: true });
      const changed = el("p", { class: "small", hidden: true }, helpLink("forms.colony.conflict", null, "Help: a record changed meanwhile"));
      let busy = false;
      const go = async () => {
        if (busy) return;   // a second press while the first is being written
        busy = true;
        msg.hidden = changed.hidden = true;
        const values = {};
        for (const [name, , kind] of fields) if (kind !== "fixed") values[name] = inputs[name].value;
        try { if (await save(values)) done(true); }
        catch (e) {
          msg.textContent = e instanceof NetError ? "The server cannot be reached; nothing was written." : e.message; msg.hidden = false;
          changed.hidden = !e.conflict;
          if (colonyClosed(e)) loadColony();   // the tab behind says so too, and offers no more
        }
        finally { busy = false; }
      };
      const ok = el("button", { type: "button", class: "primary", text: "Save", title: "Ctrl+S", onclick: go });
      d.appendChild(msg);
      d.appendChild(changed);
      d.appendChild(el("div", { class: "actions" }, ok, el("button", { type: "button", text: "Cancel", onclick: () => done(null) }), el("span", { class: "small muted", text: "Ctrl+S saves" })));
      d.addEventListener("keydown", (e) => { if ((e.ctrlKey || e.metaKey) && (e.key === "s" || e.key === "S")) { e.preventDefault(); go(); } });
      setTimeout(() => { const first = Object.values(inputs).find((i) => !i.readOnly); if (first) first.focus(); }, 0);
    }, topic);
  }
  const colonyFields = (kind) => COLONY_FIELDS[kind].fields.map(([n, l, k]) =>
    k === "pair" ? [n, l, "select", [["", "—"]].concat(CO.data.pairs.map((p) => [p.pair_code, p.pair_code + (p.retired_on ? " (retired)" : "")]))]
      : k === "person" ? [n, l, "select", [["", "—"]].concat(CO.data.people.map((x) => [x.person_id, x.full_name]))] : [n, l, k]);

  // The id N after ID: its last run of digits counted on, at the same width
  // ("SUBJ-ID-0099" -> "SUBJ-ID-0100"); "" for an id that ends in no digit.
  function idAfter(id, n) {
    const m = /^(.*?)([0-9]+)$/.exec(id);
    return m ? m[1] + String(BigInt(m[2]) + BigInt(n)).padStart(m[2].length, "0") : "";
  }
  // What the records suggest for a new litter. A suggestion only: it is put
  // in the fields where the person sees and changes it, and the reason is
  // shown. The id follows the highest of the ids written like the litter's
  // entered last (the commonest kind, of several entered at once); the
  // number follows the pair's highest, unless a litter of the pair has none
  // recorded, when the next cannot be told.
  function litterIdSuggestion() {
    const kinds = new Map();
    for (const l of CO.data.litters) {
      const m = /^(.*?)([0-9]+)$/.exec(l.litter_id);
      if (!m) continue;
      const k = kinds.get(m[1]) || { n: 0, at: -Infinity, top: null, digits: -1n };
      k.n += 1;
      k.at = Math.max(k.at, Date.parse(l.created_at));
      if (BigInt(m[2]) > k.digits) { k.digits = BigInt(m[2]); k.top = l.litter_id; }
      kinds.set(m[1], k);
    }
    const best = [...kinds.values()].sort((a, b) => b.at - a.at || b.n - a.n)[0];
    return best ? { id: idAfter(best.top, 1), after: best.top } : null;
  }
  function litterNumberSuggestion(code) {
    const of = CO.data.litters.filter((l) => l.pair_code === code);
    if (!of.length) return { number: "1", why: `no litter of pair ${code} is recorded yet` };
    if (of.some((l) => l.litter_number == null)) return { number: "", why: `pair ${code} has a litter with no number recorded, so the next is not suggested` };
    const top = Math.max(...of.map((l) => Number(l.litter_number)));
    return { number: String(top + 1), why: `the highest recorded for pair ${code} is ${top}` };
  }
  // The part of a dialog that registers pups: how many, their project and
  // species, and each one's sex and birth weight. The subject ids are
  // assigned, not typed: the database's next ones (next_pup_ids,
  // lab.fn_next_pup_ids); the server refuses any other. Returns
  // collect() giving what the server takes, or null when no pup is asked
  // for, and send(call), which gives the rows the ids that are free now when
  // the server says that others were taken, and passes the refusal on.
  function pupsEditor(box, optional) {
    const d = CO.data, MAX_PUPS = d.next_pup_ids.length;
    const count = el("input", { type: "text", inputmode: "numeric", autocomplete: "off" });
    const project = el("select", null, [["", "— choose —"]].concat(d.projects.map((p) => [p.project_id, p.name])).map(([v, t]) => el("option", { value: v, text: t })));
    const species = el("select", null, [["", "the parents’ species"]].concat(d.species.map((x) => [x.code, x.common_name])).map(([v, t]) => el("option", { value: v, text: t })));
    const body = el("tbody"), table = el("div", { class: "table-wrap", hidden: true }, el("table", { class: "pup-rows" },
      el("thead", null, el("tr", null, ["Subject id", "Sex", "Birth weight (g)"].map((h) => el("th", { text: h })))), body));
    const details = el("div", { hidden: optional }, el("label", null, "Project of the pups", project), el("label", null, "Species", species));
    const pups = [];
    const wanted = () => { const t = count.value.trim(); return t === "" ? 0 : /^[1-9][0-9]{0,2}$/.test(t) && Number(t) <= MAX_PUPS ? Number(t) : NaN; };
    const number = () => pups.forEach((p, i) => { p.id.value = d.next_pup_ids[i]; });
    const resize = () => {
      const n = wanted() || 0;
      while (pups.length > n) { pups.pop(); body.lastChild.remove(); }
      while (pups.length < n) {
        const k = pups.length + 1;
        const p = { id: el("input", { type: "text", readonly: true, "aria-label": `Subject id of pup ${k}` }),
          sex: el("select", { "aria-label": `Sex of pup ${k}` }, [["U", "undetermined"], ["F", "female"], ["M", "male"]].map(([v, t]) => el("option", { value: v, text: t }))),
          weight: el("input", { type: "text", inputmode: "decimal", autocomplete: "off", "aria-label": `Birth weight of pup ${k} in g` }) };
        pups.push(p);
        body.appendChild(el("tr", null, el("td", null, p.id), el("td", null, p.sex), el("td", null, p.weight)));
      }
      number();
      table.hidden = !n;
      if (optional) details.hidden = !n;
    };
    count.addEventListener("input", resize);
    box.appendChild(el("h3", { text: optional ? "Pups to register now (optional)" : "Pups to register" }));
    box.appendChild(el("p", { class: "muted small", text: "Each pup becomes a subject with its birth event: born on the litter’s date, of the pair’s dam and sire. " +
      (optional ? "Leave the number empty to register them later (Add pups…). " : "") + "The subject ids are assigned in sequence. The litter’s own pup count is not changed." }));
    box.appendChild(helpLink("forms.colony.pups", null, "Help: registering pups"));
    box.appendChild(el("label", null, "How many to register", count));
    box.appendChild(details);
    box.appendChild(table);
    const send = async (call) => {
      try { return await call(); } catch (e) {
        if (e instanceof ApiError && Array.isArray(e.data.next_pup_ids)) { d.next_pup_ids = e.data.next_pup_ids; number(); }
        throw e;
      }
    };
    const collect = () => {
      const n = wanted();
      if (Number.isNaN(n)) throw new Error(`How many pups to register is a whole number from 1 to ${MAX_PUPS}.`);
      if (!n) { if (optional) return null; throw new Error("Say how many pups to register."); }
      if (!project.value) throw new Error("Choose the project of the pups.");
      return { project_id: project.value, species_code: species.value || null,
        pups: pups.map((p) => ({ subject_id: p.id.value, sex: p.sex.value, birth_weight_g: p.weight.value.trim() || null })) };
    };
    return { collect, send };
  }
  const pupsWritten = (out) => out.pups && out.pups.length ? ` ${out.pups.length} ${out.pups.length === 1 ? "pup" : "pups"} registered: ${out.pups[0].subject_id}${out.pups.length > 1 ? " to " + out.pups[out.pups.length - 1].subject_id : ""}.` : "";
  async function colonyLitter(pair) {
    const d = CO.data, spec = COLONY_FIELDS.litter, known = d.pairs.some((p) => p.pair_code === pair);
    const sid = litterIdSuggestion(), [pairField, ...rest] = colonyFields("litter");
    let pups = null;
    if (pair && !known) toast(`There is no breeder pair ${pair}: choose the pair.`, "error");
    const done = await colonyForm("Add a litter", "Dates are written YYYY-MM-DD; a field left empty is not recorded.",
      [pairField, [spec.key[0], spec.key[1], "text"]].concat(rest),
      { pair_code: known ? pair : "", litter_id: sid ? sid.id : "" },
      async (values) => {
        const add = pups.collect(), key = values.litter_id;
        delete values.litter_id;
        const out = await pups.send(() => api("POST", "api/colony/save", { kind: "litter", mode: "add", key, values, pups: add }));
        toast(`Litter ${key} added.${pupsWritten(out)}`);
        return true;
      },
      (box, inputs) => {
        const hint = el("p", { class: "muted small", id: "litter-hint" });
        let put = "";   // the number this page put in the field, if it did
        const suggest = () => {
          const p = d.pairs.find((x) => x.pair_code === inputs.pair_code.value), say = [];
          const s = p ? litterNumberSuggestion(p.pair_code) : { number: "" };
          if (inputs.litter_number.value === put) inputs.litter_number.value = put = s.number;
          if (p) say.push(`Dam ${p.dam_subject_id || "not recorded"}, sire ${p.sire_subject_id || "not recorded"}.`);
          if (sid) say.push(`The id is a suggestion: the highest like it is ${sid.after}.`);
          if (p) say.push(`Litter number: ${s.why}.`);
          if (p || sid) say.push("Change them where the breeding record says otherwise.");
          hint.textContent = say.join(" ");
        };
        inputs.pair_code.addEventListener("change", suggest);
        inputs.litter_number.closest("label").after(hint);
        suggest();
        pups = pupsEditor(box, true);
      }, "forms.colony.litters");
    if (done) loadColony();
  }
  async function colonyPups(l) {
    let pups = null;
    const done = await colonyForm(`Add pups of litter ${l.litter_id}`,
      `Pair ${l.pair_code || "not recorded"}, born ${l.born_on || "on a date not recorded"}. Pups by the breeding record: ${l.n_pups == null ? "not recorded" : l.n_pups}; births filed: ${l.births}.`,
      [], null, async () => {
        const add = Object.assign({ litter_id: l.litter_id }, pups.collect());
        const out = await pups.send(() => api("POST", "api/colony/pups", add));
        toast(`Litter ${l.litter_id}:${pupsWritten(out)}`);
        return true;
      }, (box) => { pups = pupsEditor(box, false); setTimeout(() => box.querySelector("input").focus(), 0); }, "forms.colony.pups");
    if (done) loadColony();
  }
  async function colonyRecord(kind, row) {
    const spec = COLONY_FIELDS[kind];
    const fields = [[spec.key[0], spec.key[1], row ? "fixed" : "text"]].concat(colonyFields(kind));
    const expect = row ? Object.fromEntries(spec.fields.map(([n]) => [n, row[n] == null ? null : String(row[n])])) : null;
    const done = await colonyForm(row ? `Change ${spec.title} ${row[spec.key[0]]}` : `Add a ${spec.title}`,
      row ? "Only what you change is written; the database keeps the earlier record (lab.row_history)." : "Dates are written YYYY-MM-DD; a field left empty is not recorded.",
      fields, row, async (values) => {
        const key = row ? row[spec.key[0]] : values[spec.key[0]];
        delete values[spec.key[0]];
        try {
          const out = await api("POST", "api/colony/save", { kind, mode: row ? "update" : "add", key, values, expect });
          toast(out.outcome === "unchanged" ? "Nothing was changed." : `${spec.title[0].toUpperCase() + spec.title.slice(1)} ${key} ${out.outcome}.`);
          return true;
        } catch (e) {
          if (e instanceof ApiError && e.status === 409 && !colonyClosed(e)) { await loadColony(); throw Object.assign(new Error(e.message + " The colony has been read again: close this and open the record anew."), { conflict: !!row }); }
          throw e;
        }
      }, null, { protocol: "forms.colony.protocols", pair: "forms.colony.pairs", litter: "forms.colony.litters" }[kind]);
    if (done) loadColony();
  }
  // The approved numbers of a protocol, one species at a time. The fields are
  // the chosen species' own: choosing another shows that one's number and
  // note (blank when it has none), and what was typed for the first is kept
  // for it, said below, and shown again when it is chosen. Save writes the
  // species shown; while something typed for another is not saved, the dialog
  // stays and shows it, so nothing typed is stored for another species or
  // lost unsaid. (Cancel drops what is not saved, as in every dialog.)
  async function colonyLimit(p) {
    const d = CO.data, lims = d.limits.filter((l) => l.protocol_code === p.code);
    const sp = (lims[0] && lims[0].species_code) || (d.species[0] && d.species[0].code) || "";
    const current = (code) => lims.find((l) => l.species_code === code) || null;
    const stored = (code) => { const c = current(code); return { approved_n: c ? c.approved_n : "", note: c && c.note != null ? c.note : "" }; };
    const drafts = new Map(); // species -> what is typed for it, where that is not what is stored
    let inputs = null, shown = sp, wrote = false, say = null;
    const keep = () => {
      const now = { approved_n: inputs.approved_n.value, note: inputs.note.value }, was = stored(shown);
      if (now.approved_n === was.approved_n && now.note === was.note) drafts.delete(shown); else drafts.set(shown, now);
    };
    const show = (code) => {
      const v = drafts.get(code) || stored(code);
      shown = inputs.species_code.value = code;
      inputs.approved_n.value = v.approved_n; inputs.note.value = v.note;
      tell("");
    };
    const others = () => [...drafts.keys()].filter((c) => c !== shown);
    const tell = (first) => {
      const more = others().map((c) => `${speciesName(c)} ${drafts.get(c).approved_n || "(no number)"}`);
      say.textContent = [first, more.length ? `Typed and not saved yet: ${more.join(", ")}.` : ""].filter(Boolean).join(" ");
    };
    const done = await colonyForm(`Approved numbers of ${p.code}`,
      "As the approval letter states it, per species. A number is never removed: one no longer allowed is set to 0. " +
      (lims.length ? "Now: " + lims.map((l) => `${speciesName(l.species_code)} ${l.approved_n}`).join(", ") + "." : "None is recorded yet."),
      [["species_code", "Species", "select", d.species.map((x) => [x.code, x.common_name])], ["approved_n", "Approved number", "whole"], ["note", "Note", "text"]],
      Object.assign({ species_code: sp }, stored(sp)),
      async (values) => {
        const code = values.species_code, cur = current(code);
        keep();
        if (drafts.has(code) || !others().length) {
          const out = await api("POST", "api/colony/limit", { protocol_code: p.code, species_code: code, approved_n: values.approved_n,
            note: values.note, expect: cur ? { approved_n: cur.approved_n, note: cur.note } : null })
            .catch((e) => { if (e.status === 409 && !colonyClosed(e)) e.conflict = true; throw e; });
          toast(out.outcome === "unchanged" ? "Nothing was changed." : `The approved number of ${speciesName(code)} on ${p.code} was ${out.outcome}.`);
          wrote = true;
          // what is stored now, as the server stored it (a blank note is none)
          const row = { protocol_code: p.code, species_code: code, approved_n: values.approved_n, note: values.note.trim() ? values.note : null };
          if (cur) lims[lims.indexOf(cur)] = row; else lims.push(row);
          drafts.delete(code);
        }
        const next = others()[0];
        if (next === undefined) return true;
        show(next);
        tell(`This was typed for ${speciesName(next)} and is not saved yet: Save writes it, Cancel drops it.`);
        return false;
      },
      (box, ins) => {
        inputs = ins;
        say = box.appendChild(el("p", { class: "warn small", id: "limit-unsaved", role: "status" }));
        inputs.species_code.addEventListener("change", () => { const code = inputs.species_code.value; keep(); show(code); });
      }, "forms.colony.numbers");
    if (done || wrote) loadColony();
  }
  async function colonyAssign(subject) {
    const d = CO.data;
    const prot = d.protocols.slice().sort((a, b) => (a.is_expired === true) - (b.is_expired === true) || (a.code < b.code ? -1 : 1));
    const cur = subject ? d.assignments.find((a) => a.subject_id === subject && a.is_current) : null;
    const done = await colonyForm(subject ? `Assign ${subject} another protocol` : "Assign a protocol",
      (cur ? `${subject} is on ${cur.protocol_code} now (since ${cur.assigned_on || "a date not recorded"}); that assignment stays in its history. ` : "") +
      "Leave the date empty when the record gives none: it is stored as not recorded, never made up.",
      [["subject_id", "Subject", subject ? "fixed" : "text"],
       ["protocol_code", "Protocol", "select", prot.map((p) => [p.code, p.code + (p.title ? " — " + p.title : "") + (p.is_expired === true ? " (expired)" : "")])],
       ["assigned_on", "Assigned on", "date"], ["note", "Note", "text"]],
      { subject_id: subject || "", protocol_code: (prot.find((p) => p.is_expired !== true) || prot[0] || {}).code || "" },
      async (values) => {
        const sid = subject || values.subject_id.trim();
        if (!sid) throw new Error("Give the subject.");
        await api("POST", "api/colony/assign", { subject_id: sid, protocol_code: values.protocol_code, assigned_on: values.assigned_on, note: values.note });
        toast(`${sid} is on ${values.protocol_code} now.`);
        return true;
      }, null, "forms.colony.assignments");
    if (done) loadColony();
  }
  async function colonyWithdraw(a) {
    const reason = await inputDialog(`Withdraw assignment ${a.assignment_id}?`,
      `${a.subject_id} on ${a.protocol_code}. Withdraw only an assignment entered in error (a wrong animal or protocol, one made twice); it stays in the log, marked, and the one before it is current again. To move the animal, assign it another protocol instead. Say why:`,
      "", true, "Withdraw", "forms.colony.assignments");
    if (reason === null) return;
    if (!reason.trim()) { toast("Nothing was withdrawn: a reason is needed.", "error"); return; }
    try {
      await api("POST", "api/colony/withdraw", { assignment_id: String(a.assignment_id), reason });
      toast(`Assignment ${a.assignment_id} withdrawn.`);
    } catch (e) { toast(e instanceof NetError ? "The server cannot be reached; nothing was withdrawn." : e.message, "error"); }
    loadColony();
  }

  // ---------------------------------------------------------------- dialogs
  // A dialog opened while another is open (the shortcut list, Ctrl+?) goes
  // over it, in an element of its own: what is typed in the first stays, and
  // is there again once the second is closed. A closed dialog is emptied:
  // nothing it showed stays in the document.
  function openDialog(build, topic) {
    return new Promise((resolve) => {
      const over = $("dialog").open;
      const d = over ? document.body.appendChild(el("dialog")) : clear($("dialog"));
      const done = (v) => { d.close(); clear(d); if (over) d.remove(); resolve(v); };
      build(d, done);
      d.appendChild(helpLink(topic || viewTopic(), "dialog-help")); // (last: the dialog's own first button keeps the focus)
      d.onclose = () => { if (d.isConnected && d.open) return; clear(d); if (over) d.remove(); resolve(null); }; // (open: another one by now)
      d.oncancel = (e) => { e.preventDefault(); done(null); };
      d.showModal();
    });
  }
  function confirmDialog(title, text, okText, topic) {
    return openDialog((d, done) => {
      d.appendChild(el("h2", { text: title }));
      d.appendChild(el("p", { text }));
      const ok = el("button", { type: "button", class: "primary", text: okText || "OK", onclick: () => done(true) });
      d.appendChild(el("div", { class: "actions" }, ok, el("button", { type: "button", text: "Cancel", onclick: () => done(false) })));
      setTimeout(() => ok.focus(), 0);
    }, topic).then((v) => v === true);
  }
  function inputDialog(title, text, value, multiline, okText, topic) {
    return openDialog((d, done) => {
      d.appendChild(el("h2", { text: title }));
      d.appendChild(el("p", { class: "muted", text }));
      const inp = el(multiline ? "textarea" : "input", { rows: multiline ? 4 : null });
      inp.value = value || "";
      inp.className = "wide";
      const ok = el("button", { type: "button", class: "primary", text: okText || "Save", onclick: () => done(inp.value) });
      inp.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey || !multiline)) { e.preventDefault(); done(inp.value); } });
      d.appendChild(inp);
      d.appendChild(el("div", { class: "actions" }, ok, el("button", { type: "button", text: "Cancel", onclick: () => done(null) }), multiline ? el("span", { class: "small muted", text: "Ctrl+Enter saves" }) : null));
      setTimeout(() => inp.focus(), 0);
    }, topic);
  }
  function infoDialog(title, body, topic) {
    return openDialog((d, done) => {
      d.appendChild(el("h2", { text: title }));
      d.appendChild(body);
      const ok = el("button", { type: "button", class: "primary", text: "Close", onclick: () => done(true) });
      d.appendChild(el("div", { class: "actions" }, ok));
      setTimeout(() => ok.focus(), 0);
    }, topic);
  }
  let helpOpen = false;
  async function showHelp() {
    if (helpOpen) return;
    helpOpen = true;
    const rows = [["Ctrl+S", "Save the entry, or publish the template being edited"], ["Ctrl+K", "Go to the subject search"], ["Ctrl+E", "Change the note of the entry row that has focus (Tab to a row)"],
      ["Alt+P", "Go to the plot of a field over the subject's sessions"], ["← → Home End", "In the plot: read the values session by session"],
      ["Alt+1 / Alt+2 / Alt+3 / Alt+4", "Enter data / Templates / Unsent / Colony"], ["Ctrl+S", "In a colony dialog: save the record"], ["Ctrl+O", "Import entries from a file made by Download (JSON), on the Unsent tab"],
      ["↑ ↓ Enter", "Choose a subject in the search results"], ["Esc", "Close a dialog or the search results"], ["Ctrl+?", "This list"]];
    if (helpBase !== "") rows.push(["F1", "Help on the wiki for what is on the screen"]);
    try { await infoDialog("Keyboard shortcuts", el("table", null, el("tbody", null, rows.map(([k, v]) => el("tr", null, el("td", null, el("kbd", { text: k })), el("td", { text: v }))))), "forms.shortcuts"); } finally { helpOpen = false; }
  }

  // ------------------------------------------------------------- keyboard
  function onKey(e) {
    const ctrl = e.ctrlKey || e.metaKey;
    if (ctrl && (e.key === "?" || (e.shiftKey && e.key === "/"))) { e.preventDefault(); showHelp(); return; }
    if (e.key === "F1" && !ctrl && !e.altKey) { e.preventDefault(); if (!e.repeat) openHelp(); return; } // (never the browser's own help)
    if (!S.session) return;
    const digit = /^Digit[1-9]$/.test(e.code || "") ? e.code.slice(5) : e.key;
    const view = e.altKey && !ctrl ? Object.keys(VIEWS)[Number(digit) - 1] : undefined;
    // e.code as well: with Alt (Option) held, a Mac keyboard gives another character for the key
    const plot = e.altKey && !ctrl && (e.code === "KeyP" || e.key === "p" || e.key === "P");
    // While a dialog is open the shortcuts of the page behind it do nothing
    // (and nor does what the browser would do with the keys): a dialog has
    // its own, and is left only by its buttons or Esc.
    if ($("dialog").open || helpOpen) {
      if (view || plot || (ctrl && !e.altKey && ["s", "k", "o"].includes((e.key || "").toLowerCase()))) e.preventDefault();
      return;
    }
    if (ctrl && (e.key === "s" || e.key === "S")) {
      e.preventDefault();
      if (S.view === "templates" && S.builder && S.saveAction) S.saveAction();
      else if (S.view === "enter" && !$("entry-panel").hidden && S.inst && S.saveEntryAction) S.saveEntryAction();
      return;
    }
    if (ctrl && (e.key === "k" || e.key === "K")) { e.preventDefault(); showView("enter"); $("subject-search").focus(); $("subject-search").select(); return; }
    if (ctrl && !e.altKey && (e.key === "o" || e.key === "O")) { e.preventDefault(); chooseImport(); return; }
    if (ctrl && (e.key === "e" || e.key === "E")) {
      const tr = document.activeElement && document.activeElement.closest && document.activeElement.closest("tr.focusable");
      if (tr && tr._entry) { e.preventDefault(); editNote(tr._entry); }
      return;
    }
    if (view) { e.preventDefault(); showView(view); return; }
    if (plot) { e.preventDefault(); goToPlot(); }
  }

  // ------------------------------------------------------- service worker
  // forms-sw.js keeps a copy of the page, so that it opens while the server
  // cannot be reached (it needs HTTPS, or localhost). It is asked how it
  // served this page; once a newer copy takes over, a page opened from the
  // older copy offers a reload.
  function startWorker() {
    const note = $("worker-note");
    const say = (t) => { note.textContent = t; note.hidden = false; };
    if (!("serviceWorker" in navigator)) { say("This page cannot be opened while the server is down: this browser does not keep pages for that (no service workers)."); return; }
    if (!window.isSecureContext) { say("This page cannot be opened while the server is down: that needs the page served over HTTPS (or from this computer, localhost)."); return; }
    const sw = navigator.serviceWorker;
    SW.controlled = !!sw.controller;
    sw.addEventListener("message", (e) => {
      if (!e.data || e.data.type !== "caraslab-forms-status") return;
      SW.fromCache = e.data.fromCache === true;
      SW.savedAt = typeof e.data.savedAt === "string" ? e.data.savedAt : null;
      paintOffline();
    });
    sw.addEventListener("controllerchange", () => {
      if (SW.controlled && SW.fromCache) banner("A newer version of this page has been kept from the server. Reload the page when you are not in the middle of an entry; entries not yet sent are kept.");
      SW.controlled = true;
    });
    if (sw.startMessages) sw.startMessages();
    if (sw.controller) sw.controller.postMessage({ type: "caraslab-forms-status?" });
    sw.register("forms-sw.js", { scope: "./", updateViaCache: "none" })
      .then((reg) => { SW.reg = reg; say("This page is kept in this browser, so it opens while the server is down."); })
      .catch((e) => { say(`This page could not be kept for opening while the server is down (${e.message}).`); });
  }
  // The server answers again: a changed page is kept (the browser fetches
  // forms-sw.js, and installs it when it differs).
  function checkForNewerPage() { if (SW.reg) SW.reg.update().catch(() => { /* next time */ }); }

  // ------------------------------------------------------------------ boot
  function applyTheme(t) {
    if (t === "light" || t === "dark") document.documentElement.dataset.theme = t;
    else delete document.documentElement.dataset.theme;
  }
  async function boot() {
    applyTheme(lsGet("caraslab-forms-theme", ""));
    $("btn-theme").addEventListener("click", () => {
      const cur = document.documentElement.dataset.theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
      const next = cur === "dark" ? "light" : "dark";
      applyTheme(next); lsSet("caraslab-forms-theme", next);
    });
    $("btn-help").addEventListener("click", showHelp);
    $("btn-logout").addEventListener("click", doLogout);
    $("login-form").addEventListener("submit", doLogin);
    for (const t of document.querySelectorAll(".tab")) t.addEventListener("click", () => showView(t.dataset.view));
    $("btn-projects").addEventListener("click", projectsDialog);
    const search = $("subject-search");
    search.addEventListener("input", debounce(searchSubjects, 200));
    search.addEventListener("keydown", searchKeys);
    search.addEventListener("blur", () => setTimeout(() => { $("subject-results").hidden = true; }, 150));
    $("btn-send-now").addEventListener("click", async () => {
      if (S.online === false) await askSession();
      // A send may be on its way already (the server's answer just above
      // starts one, and so does the retry timer): what it sends is what this
      // press sent, so it is waited for and counted, never "nothing".
      let sent = 0;
      if (flushing && flushRun) { try { sent += (await flushRun).sent; } catch (e) { /* reported by that send */ } }
      const r = await flush(null, true);
      sent += r && r.sent ? r.sent : 0;
      const aside = r && r.aside ? ` The server could not store ${r.aside === 1 ? "one item" : r.aside + " items"}: see the list.` : "";
      toast((sent ? `${sent} sent.` : "Nothing could be sent now.") + aside, aside ? "error" : null);
    });
    $("btn-download-json").addEventListener("click", () => downloadOutbox("json"));
    $("btn-download-csv").addEventListener("click", () => downloadOutbox("csv"));
    $("btn-import").addEventListener("click", chooseImport);
    $("import-file").addEventListener("change", (e) => { const f = e.target.files && e.target.files[0]; e.target.value = ""; if (f) importOutbox(f); });
    $("btn-send-imported").addEventListener("click", () => reviewImported(null));
    document.addEventListener("keydown", onKey);
    const again = () => { if (S.online === false) { stopProbe(); probe(); } flush(); };
    window.addEventListener("online", again);
    // shown again after a while: the form may have been moved to another version meanwhile
    let seenAt = Date.now();
    const look = () => { if (S.session && S.subject && S.online !== false && Date.now() - seenAt > 5000) { seenAt = Date.now(); versionMoved(); } };
    document.addEventListener("visibilitychange", () => { if (document.hidden) { seenAt = Date.now(); return; } again(); look(); });
    window.addEventListener("focus", look);
    window.addEventListener("beforeunload", (e) => {
      if (OB.pendingCount || formUnsaved() || builderUnsaved()) { e.preventDefault(); e.returnValue = ""; }
    });
    await obInit();
    await cxInit();
    startWorker();
    await refreshOutboxCount();
    await completeLogout();
    let sess = null;
    try { sess = await api("GET", "api/session", null, null, PROBE_TIMEOUT_MS); } catch (e) { sess = null; }
    setHelpBase(sess);
    paintHelp();
    if (colonyHash()) S.view = "colony";
    window.addEventListener("hashchange", () => { if (colonyHash() && S.session) showView("colony"); });
    const last = lsGet("caraslab-forms-subject", "");
    if (sess && sess.signed_in) {
      await signedIn(sess);
      if (last) pickSubject(last);
    } else if (!sess && S.online === false && await restoreOffline()) {
      if (last) pickSubject(last);
    } else if (S.online === false) {
      const rec = await knownSession();
      showSignedOut("The forms server cannot be reached, and signing in needs it." + (rec ? ` The last sign-in in this browser, ${rec.login}'s, ended at ${fmtDateTime(new Date(rec.expires_at))} as the server last stated it, so no entry can be made until it answers.` : "") + " Entries already in this browser are kept.");
    } else showSignedOut("");
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
