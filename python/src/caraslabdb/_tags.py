"""Tags: the vocabulary, the assignment log and the filters."""

from __future__ import annotations

import datetime
from typing import Any

from . import _values as V
from ._errors import CarasLabDBError, warn
from ._reference import _set
from ._rows import Rows


class Tags:
    """Mixin: namespace:value tags on events, artifacts, subjects, sessions and projects."""

    # ------------------------------------------------------------------
    # Vocabulary
    # ------------------------------------------------------------------
    def get_tag_namespaces(self, *, namespace: str | None = None,
                           applies_to: str | None = None) -> Rows:
        """Tag namespaces and their policies, ordered by namespace.

        applies_to= keeps the namespaces whose tags can be put on that kind
        of row. The applies_to column comes back as comma-separated text
        ("event,artifact"), as in the MATLAB class.
        """
        extra = []
        if V.is_provided(applies_to):
            extra.append(("%s = ANY (applies_to)", [V.check_kind(applies_to)]))
        clause, params = self._where({"namespace": V.as_text(namespace, "namespace")}, extra)
        return self._fetch(
            "SELECT namespace, description, mutability, cardinality, open_vocabulary, "
            "array_to_string(applies_to, ',') AS applies_to, created_at, created_by "
            f"FROM {self._t('tag_namespace')}{clause} ORDER BY namespace", params)

    def get_tags(self, *, namespace: str | None = None, include_retired: bool = False) -> Rows:
        """Registered tags (the vocabulary), ordered by namespace, value.

        Retired tags are left out unless include_retired=True.
        """
        extra = [] if V.flag_or(include_retired, False) else [("retired_at IS NULL", [])]
        return self._select_from("tag", {"namespace": V.as_text(namespace, "namespace")},
                                 order_by="namespace, value", where=extra)

    def add_tag_namespace(self, *, namespace: str, mutability: str, cardinality: str,
                          applies_to: Any, open_vocabulary: bool = True,
                          description: str | None = None,
                          created_by: str | None = None) -> str:
        """Create a tag namespace and the policy its tags obey; returns the namespace.

        namespace: a lower-case letter followed by at most 31 of a-z, 0-9
        and _ (not normalised: "Probe_Site" is rejected). mutability:
        "mutable" (a tag can later be removed or replaced) or "immutable"
        (once on a row it is permanent). cardinality: "single" (at most one
        current tag of the namespace per row) or "multi". applies_to: the
        kinds of row its tags may be put on. open_vocabulary=True lets
        add_tag / set_tag create a new value on first use; False requires
        register_tag first, so a typo cannot become vocabulary.

        Choose the policy carefully: once any tag of the namespace has been
        assigned, the database freezes mutability and cardinality and lets
        applies_to only grow.
        """
        if not isinstance(namespace, str) or not V._TAG_NAMESPACE_RE.fullmatch(namespace):
            raise V.invalid(
                f"namespace '{namespace}' must be a lower-case letter followed by at most 31 "
                "of a-z, 0-9 and _.")
        for value, allowed, what in ((mutability, ("mutable", "immutable"), "mutability"),
                                     (cardinality, ("single", "multi"), "cardinality")):
            if value not in allowed:
                raise V.invalid(f"{what} must be one of: {', '.join(allowed)} (got '{value}').")
        kinds = V.applies_to(applies_to)
        names = ["namespace", "mutability", "cardinality", "applies_to"]
        placeholders = ["%s", "%s", "%s", "%s::text[]"]
        params: list = [namespace, mutability, cardinality, kinds]
        for name, value in (("open_vocabulary", V.as_bool(open_vocabulary, "open_vocabulary")),
                            ("description", V.as_text(description, "description")),
                            ("created_by", self._by(created_by, "created_by"))):
            if value is not None:
                names.append(name)
                placeholders.append("%s")
                params.append(value)
        self._exec(f"INSERT INTO {self._t('tag_namespace')} ({', '.join(names)}) "
                   f"VALUES ({', '.join(placeholders)})", params)
        return namespace

    def update_tag_namespace(self, namespace: str, *, description: str | None = None,
                             open_vocabulary: bool | None = None, applies_to: Any = None,
                             mutability: str | None = None,
                             cardinality: str | None = None) -> None:
        """Edit a tag namespace in place (lab.row_history records the change).

        Only the arguments supplied are changed; applies_to is the complete
        new list of kinds. Once any tag of the namespace has been assigned
        the database freezes its policy: mutability and cardinality can no
        longer change and applies_to may only grow.
        """
        V.check_member(mutability, ("mutable", "immutable"), "mutability")
        V.check_member(cardinality, ("single", "multi"), "cardinality")
        assignments, params = [], []
        for name, value, cast in (
                ("description", V.as_text(description, "description"), ""),
                ("open_vocabulary", V.as_bool(open_vocabulary, "open_vocabulary"), ""),
                ("applies_to", V.applies_to(applies_to) if V.as_list(applies_to) else None,
                 "::text[]"),
                ("mutability", mutability, ""),
                ("cardinality", cardinality, "")):
            if value is not None:
                assignments.append(f"{name} = %s{cast}")
                params.append(value)
        if not assignments:
            warn("nothingToUpdate",
                 f"No columns were supplied; {self._t('tag_namespace')} was not changed.")
            return
        found = self._fetch(
            f"UPDATE {self._t('tag_namespace')} SET {', '.join(assignments)} "
            "WHERE namespace = %s RETURNING namespace",
            params + [V.as_text(namespace, "namespace")])
        if not found:
            raise CarasLabDBError("tagNamespaceNotFound", f"No tag namespace {namespace}.")

    def register_tag(self, tag: str, *, description: str | None = None,
                     created_by: str | None = None) -> str:
        """Add a tag to the vocabulary without putting it on anything; returns the canonical tag.

        The deliberate way to add a value to a namespace with a closed
        vocabulary (stage, qc), where add_tag / set_tag refuse to create
        values. Registering a tag that already exists changes nothing; if
        that tag is retired a "tagRetired" warning says so.
        """
        namespace, _ = V.parse_tag(tag)
        tag = V.normalize_tag(tag)
        if not self._fetch(f"SELECT 1 AS present FROM {self._t('tag_namespace')} "
                           "WHERE namespace = %s", [namespace]):
            raise CarasLabDBError(
                "tagNamespaceNotFound",
                f"Tag namespace {namespace} does not exist (tag {tag}). Create it with "
                "add_tag_namespace, or write the tag without a colon to use the default "
                "'tag' namespace.")
        values = {"tag": tag}
        _set(values, "description", V.as_text(description, "description"))
        _set(values, "created_by", self._by(created_by, "created_by"))
        inserted = self._insert("tag", values, returning="tag",
                                suffix=" ON CONFLICT (tag) DO NOTHING")
        if inserted is None:
            found = self._fetch(
                f"SELECT (retired_at IS NOT NULL) AS is_retired FROM {self._t('tag')} "
                "WHERE tag = %s", [tag])
            if found and found[0]["is_retired"]:
                warn("tagRetired",
                     f"Tag {tag} is already registered but retired, so it cannot be assigned. "
                     "Use retire_tag(..., unretire=True) to bring it back.")
        return tag

    def retire_tag(self, tag: str, *, unretire: bool = False) -> None:
        """Retire a tag (no new assignments), or bring it back.

        A tag is never renamed or deleted, because the assignment log refers
        to it by name: retire it and register the replacement. Rows that
        carry it keep it until it is removed. Retiring a tag that is already
        retired (or un-retiring a live one) changes nothing.
        """
        tag = V.normalize_tag(tag)
        found = self._fetch(
            f"SELECT (retired_at IS NOT NULL) AS is_retired FROM {self._t('tag')} "
            "WHERE tag = %s", [tag])
        if not found:
            raise CarasLabDBError("tagNotFound", f"No registered tag {tag}.")
        if found[0]["is_retired"] != V.flag_or(unretire, False):
            return      # already in the requested state
        self._update("tag", {"retired_at": None if V.flag_or(unretire, False) else _now()}, "tag", tag)

    # ------------------------------------------------------------------
    # Tags on rows
    # ------------------------------------------------------------------
    def add_tag(self, kind: str, entity_id: str, tags: Any, *, note: str | None = None,
                applied_by: str | None = None) -> list[int]:
        """Put one or more tags on an event, artifact, subject, session or project.

            db.add_tag("artifact", aid, "topic:tonotopy")
            db.add_tag("subject", "G-0421", ["cohort:a", "auditory_cortex"])

        Each tag is normalised and validated locally (normalize_tag),
        duplicates are dropped, and each is written with lab.fn_tag, so the
        database applies the namespace's policy: a new value of an open
        namespace is registered on first use; in a mutable single-valued
        namespace the new tag replaces the current one; a tag already
        current on the row, a second value of an immutable single-valued
        namespace, a retired tag or a kind outside the namespace's
        applies_to raise the database's error. Several tags are written in
        one transaction: all or none.

        Returns the assignment_id of each tag's 'add' row.
        """
        return self._apply_tags(kind, entity_id, tags, "add", note, applied_by)

    def remove_tag(self, kind: str, entity_id: str, tags: Any, *, note: str | None = None,
                   applied_by: str | None = None) -> list[int]:
        """Take one or more tags off a row; returns the assignment_id of each 'remove' row.

        Writes a 'remove' row to the append-only assignment log; the earlier
        'add' is kept as history. The database refuses to remove a tag the
        row does not currently carry, or any tag of an immutable namespace.
        """
        return self._apply_tags(kind, entity_id, tags, "remove", note, applied_by)

    def set_tag(self, kind: str, entity_id: str, tag: str, *, note: str | None = None,
                applied_by: str | None = None) -> dict:
        """Set the value of a single-valued namespace on a row ("stage is now X").

            db.set_tag("artifact", aid, "stage:raw")
            db.set_tag("artifact", aid, "stage:preprocessed")   # replaces stage:raw

        Only accepts a single-valued namespace ("notSingleValued" otherwise:
        setting a tag of a multi-valued namespace would silently add a value
        instead of replacing one), and is idempotent: when TAG is already
        the row's current value nothing is written. Otherwise it writes
        through lab.fn_tag, so the namespace's policy still applies.

        Returns a dict: assignment_id (of the row that makes TAG current)
        and changed (whether anything was written).
        """
        pk = V.ENTITY_PK[V.check_kind(kind)]
        namespace, _ = V.parse_tag(tag)
        tag = V.normalize_tag(tag)
        entity_id = V.as_text(entity_id, "entity_id")
        found = self._fetch(f"SELECT cardinality FROM {self._t('tag_namespace')} "
                            "WHERE namespace = %s", [namespace])
        if not found:
            raise CarasLabDBError(
                "tagNamespaceNotFound",
                f"Tag namespace {namespace} does not exist (tag {tag}).")
        if found[0]["cardinality"] != "single":
            raise CarasLabDBError(
                "notSingleValued",
                "set_tag replaces the one current value of a single-valued namespace, but "
                f"namespace {namespace} is multi-valued. Use add_tag / remove_tag for {tag}.")
        current = self._fetch(
            f"SELECT assignment_id, tag FROM {self._t('tag_current')} "
            f"WHERE entity_kind = %s AND {pk} = %s AND namespace = %s ORDER BY tag",
            [kind, entity_id, namespace])
        for row in current:
            if row["tag"] == tag:
                return {"assignment_id": row["assignment_id"], "changed": False}
        assignment_id = self._fn_tag(kind, entity_id, tag, "add", V.as_text(note, "note"),
                                     self._by(applied_by, "applied_by"))
        return {"assignment_id": assignment_id, "changed": True}

    def get_entity_tags(self, kind: str, entity_id: str, *, history: bool = False) -> Rows:
        """The tags of one event, artifact, subject, session or project.

        history=False (the default) reads lab.tag_current: one row per tag
        the row carries now, ordered by tag. history=True reads the
        lab.tag_assignment log: every 'add' and 'remove' ever written for
        it, oldest first.
        """
        pk = V.ENTITY_PK[V.check_kind(kind)]
        where = f" WHERE x.entity_kind = %s AND x.{pk} = %s"
        params = [kind, V.as_text(entity_id, "entity_id")]
        if V.flag_or(history, False):
            return self._fetch(
                "SELECT x.assignment_id, x.tag, "
                "CASE WHEN t.namespace = 'tag' THEN t.value ELSE t.tag END AS display_tag, "
                f"x.op, x.applied_at, x.applied_by, x.note FROM {self._t('tag_assignment')} x "
                f"JOIN {self._t('tag')} t ON t.tag = x.tag{where} "
                "ORDER BY x.applied_at, x.assignment_id", params)
        return self._fetch(
            "SELECT x.tag, x.display_tag, x.namespace, x.value, x.applied_at, x.applied_by, "
            f"x.note, x.assignment_id FROM {self._t('tag_current')} x{where} ORDER BY x.tag",
            params)

    def find_by_tags(self, kind: str, *, tags: Any = None, any_tags: Any = None,
                     not_tags: Any = None, active_only: bool | None = None) -> list[str]:
        """Ids of every row of KIND matching a tag filter (lab.fn_find_by_tags), in id order.

        A row matches when it currently carries every tag in tags, at least
        one in any_tags (when given) and none in not_tags. Untagged rows are
        candidates too, so a not_tags-only filter finds them, and a call
        with no tokens returns every row of the kind. active_only (default:
        use_active_views) skips superseded and retracted events and
        artifacts. A token that names an unknown namespace or tag raises
        "tagFilterProblem".
        """
        V.check_kind(kind)
        groups = [V.tag_tokens(tags), V.tag_tokens(any_tags), V.tag_tokens(not_tags)]
        self._check_tag_filter(kind, [t for group in groups for t in group])
        placeholders, params = [], [kind]
        for group in groups:
            placeholder, bound = self._text_array(group)
            placeholders.append(placeholder)
            params.extend(bound)
        params.append(self._active(active_only))
        return self._fetch(
            f"SELECT entity_id FROM {self._t('fn_find_by_tags')}"
            f"(%s, {', '.join(placeholders)}, %s) ORDER BY entity_id", params).column("entity_id")

    # ------------------------------------------------------------------
    # Private
    # ------------------------------------------------------------------
    def _apply_tags(self, kind: str, entity_id: Any, tags: Any, op: str, note: Any,
                    applied_by: Any) -> list[int]:
        V.check_kind(kind)
        entity_id = V.as_text(entity_id, "entity_id")
        if entity_id is None:
            raise V.invalid("entity_id is required.")
        # Canonical first, then de-duplicated, so "Pilot" and "pilot" are one write.
        tags = V.unique_in_order(V.normalize_tag(t) for t in V.as_list(tags))
        if not tags:
            raise V.invalid("At least one tag is required.")
        note = V.as_text(note, "note")
        by = self._by(applied_by, "applied_by")
        if len(tags) == 1:
            return [self._fn_tag(kind, entity_id, tags[0], op, note, by)]
        with self._transaction():
            return [self._fn_tag(kind, entity_id, tag, op, note, by) for tag in tags]

    def _fn_tag(self, kind: str, entity_id: str, tag: str, op: str, note: str | None,
                by: str | None) -> int:
        """One call of lab.fn_tag; returns the assignment_id it wrote."""
        return self._fetch(
            f"SELECT {self._t('fn_tag')}(%s, %s, %s, %s, %s, %s::uuid) AS assignment_id",
            [kind, entity_id, tag, op, note, by])[0]["assignment_id"]


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)
