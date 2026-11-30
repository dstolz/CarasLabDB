classdef Tags
    % labclient.Tags  The lab database's tag syntax and filter grammar, for tags a toolbox holds on this computer.
    %   A toolbox that shows or filters by tags without the database at hand
    %   (the tags labclient.SubjectCache keeps) uses the same rules as the
    %   database, the GUI and the dashboards (design_docs/tagging.md §1, §2
    %   and §7). All static and pure: text in, text out, never the network.
    %
    %     [tag, ok] = labclient.Tags.canonical(" Stage:Raw ")   % "stage:raw", true
    %     [tag, ok] = labclient.Tags.canonical("Pilot")         % "tag:pilot", true (a bare tag)
    %     [tag, ok] = labclient.Tags.canonical("my tag")        % "", false: rejected, never repaired
    %     d = labclient.Tags.display(["tag:pilot" "cohort:a"])  % ["pilot" "cohort:a"]
    %     [ns, value] = labclient.Tags.parts("cohort:a")        % "cohort", "a"
    %
    %     [f, problems] = labclient.Tags.parseFilter("cohort:a -qc:fail topic:*")
    %     tf = labclient.Tags.match(tags, f)        % TAGS: the current tags of one row
    %     tf = labclient.Tags.match(tags, "cohort:a -qc:fail")
    %
    %   The filter is the string grammar of the dashboards and the GUI:
    %   tokens separated by spaces that must ALL hold; a leading "-" negates a
    %   token; "ns:*" means any tag of namespace ns; a bare word is a bare tag
    %   (tag:<word>); case does not matter. F is a struct with All and None
    %   (canonical tokens, string rows). A token that is not a tag is left out
    %   of F and named in PROBLEMS (one sentence each); an empty filter
    %   matches every row.
    %
    %   What this cannot do is what needs the vocabulary: the database
    %   refuses a filter that names a tag nobody registered
    %   (lab.fn_tag_filter_problems), so a typo in "-qc:fial" is caught
    %   there. Here such a token simply matches nothing; a caller that has
    %   the tags of the rows it filters can say so with unmatched().
    %
    %     t = labclient.Tags.unmatched(f, allTags)  % the tokens of F no tag in ALLTAGS satisfies
    %
    %   See also labclient.SubjectCache.

    properties (Constant)
        BareNamespace = "tag"
        NamespacePattern = "^[a-z][a-z0-9_]{0,31}$"
        ValuePattern = "^[a-z0-9][a-z0-9_.-]{0,63}$"
    end

    methods (Static)
        function [tag, ok] = canonical(text)
            %canonical  TEXT as the database stores a tag ("" and false when it is not one).
            %   Lower case, the ends trimmed, "tag:" put before a bare tag;
            %   nothing else is repaired. TEXT may be an array: TAG and OK
            %   have its size.
            text = string(text);
            tag = strings(size(text));
            ok = false(size(text));
            for k = 1:numel(text)
                t = text(k);
                if ismissing(t); continue; end
                t = lower(strtrim(t));
                if t == ""; continue; end
                if ~contains(t, ":"); t = labclient.Tags.BareNamespace + ":" + t; end
                [ns, value] = labclient.Tags.parts(t);
                if isempty(regexp(char(ns), char(labclient.Tags.NamespacePattern), "once")) || ...
                        isempty(regexp(char(value), char(labclient.Tags.ValuePattern), "once"))
                    continue
                end
                tag(k) = t;
                ok(k) = true;
            end
        end

        function [ns, value] = parts(tags)
            %parts  The namespace and the value of each canonical tag (split at its first colon).
            tags = string(tags);
            ns = strings(size(tags));
            value = strings(size(tags));
            for k = 1:numel(tags)
                t = tags(k);
                if ismissing(t); continue; end
                i = strfind(t, ":");
                if isempty(i)
                    ns(k) = labclient.Tags.BareNamespace;
                    value(k) = t;
                else
                    ns(k) = extractBefore(t, i(1));
                    value(k) = extractAfter(t, i(1));
                end
            end
        end

        function d = display(tags)
            %display  Each tag as it is shown: a bare tag without its "tag:".
            d = string(tags);
            bare = startsWith(d, labclient.Tags.BareNamespace + ":");
            bare(ismissing(bare)) = false;
            d(bare) = extractAfter(d(bare), strlength(labclient.Tags.BareNamespace) + 1);
        end

        function [f, problems] = parseFilter(expr)
            %parseFilter  The filter text EXPR as a struct All, None; PROBLEMS names the tokens that are no tags.
            f = struct("All", strings(1, 0), "None", strings(1, 0));
            problems = strings(0, 1);
            expr = string(expr);
            if isempty(expr) || all(ismissing(expr)); return; end
            expr = strjoin(expr(~ismissing(expr)), " ");
            tokens = split(strtrim(expr));
            tokens = reshape(tokens(strlength(tokens) > 0), 1, []);
            for t = tokens
                negate = startsWith(t, "-");
                body = t;
                if negate; body = extractAfter(t, 1); end
                tag = labclient.Tags.token(body);
                if tag == ""
                    problems(end + 1, 1) = """" + t + """ is not a tag: write namespace:value, a bare word, " + ...
                        "or namespace:* (letters, digits, _ . -)."; %#ok<AGROW>
                    continue
                end
                if negate
                    f.None(end + 1) = tag;
                else
                    f.All(end + 1) = tag;
                end
            end
            f.All = unique(f.All, "stable");
            f.None = unique(f.None, "stable");
        end

        function tf = match(tags, f)
            %match  Whether a row whose current tags are TAGS passes the filter F (a parseFilter struct, or text).
            if ~isstruct(f); f = labclient.Tags.parseFilter(f); end
            tags = labclient.Tags.held(tags);
            tf = true;
            for t = reshape(f.All, 1, [])
                if ~labclient.Tags.has(tags, t); tf = false; return; end
            end
            for t = reshape(f.None, 1, [])
                if labclient.Tags.has(tags, t); tf = false; return; end
            end
        end

        function t = unmatched(f, allTags)
            %unmatched  The tokens of filter F that none of ALLTAGS satisfies (a typo, or a tag nothing here carries).
            if ~isstruct(f); f = labclient.Tags.parseFilter(f); end
            allTags = labclient.Tags.held(allTags);
            t = strings(1, 0);
            for x = [reshape(f.All, 1, []), reshape(f.None, 1, [])]
                if ~labclient.Tags.has(allTags, x); t(end + 1) = x; end %#ok<AGROW>
            end
            t = labclient.Tags.display(t);
        end
    end

    methods (Static, Access = private)
        function tag = token(body)
            %token  One filter token as a canonical tag or "ns:*" ("" when it is neither).
            body = lower(strtrim(string(body)));
            tag = "";
            if endsWith(body, ":*")
                ns = extractBefore(body, strlength(body) - 1);
                if ~isempty(regexp(char(ns), char(labclient.Tags.NamespacePattern), "once"))
                    tag = ns + ":*";
                end
                return
            end
            [c, ok] = labclient.Tags.canonical(body);
            if ok; tag = c; end
        end

        function tags = held(tags)
            %held  TAGS as a row of canonical tags (what is no tag is dropped).
            tags = reshape(string(tags), 1, []);
            tags = tags(~ismissing(tags));
            [c, ok] = labclient.Tags.canonical(tags);
            tags = c(ok);
        end

        function tf = has(tags, token)
            if endsWith(token, ":*")
                tf = any(startsWith(tags, extractBefore(token, strlength(token))));
            else
                tf = any(tags == token);
            end
        end
    end
end
