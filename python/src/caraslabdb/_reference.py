"""Reference tables, projects, subjects and sessions (the mutable tables)."""

from __future__ import annotations

from typing import Any

from . import _values as V
from ._errors import CarasLabDBError
from ._rows import Rows


def _set(values: dict, name: str, value: Any) -> None:
    """Add NAME = VALUE only if VALUE is provided, so the default / NULL applies otherwise."""
    if V.is_provided(value):
        values[name] = value


def _apply_clear(values: dict, clear: Any, clearable: tuple[str, ...]) -> None:
    """Add "column = NULL" for each column named in CLEAR.

    The names must come from CLEARABLE, the fixed list of nullable columns
    the calling method edits, so a caller's text can only select one of
    those identifiers. A column that is also set raises "clearAndSet".
    """
    columns = V.unique_in_order(V.as_list(clear))
    if any(c not in clearable for c in columns):
        raise V.invalid("clear must name columns from: " + ", ".join(clearable) + ".")
    both = [c for c in columns if c in values]
    if both:
        raise CarasLabDBError(
            "clearAndSet", "A column cannot be both cleared and set: " + ", ".join(both) + ".")
    for column in columns:
        values[column] = None


class Reference:
    """Mixin: lookup tables, projects, subjects, sessions."""

    # ------------------------------------------------------------------
    # Reference / lookup inserts
    # ------------------------------------------------------------------
    def add_person(self, *, full_name: str, email: str | None = None, role: str | None = None,
                   is_active: bool = True) -> str:
        """Insert a person; returns the generated person_id."""
        values = {"full_name": V.as_text(full_name, "full_name")}
        _set(values, "email", V.as_text(email, "email"))
        _set(values, "role", V.as_text(role, "role"))
        values["is_active"] = V.as_bool(is_active, "is_active")
        return self._insert_returning("person", values, "person_id")

    def add_storage_root(self, *, name: str, description: str | None = None) -> int:
        """Insert a storage root; returns the generated root_id."""
        values = {"name": V.as_text(name, "name")}
        _set(values, "description", V.as_text(description, "description"))
        return self._insert_returning("storage_root", values, "root_id")

    def add_species(self, *, code: str, common_name: str) -> str:
        """Insert a species row (natural key = code); returns code."""
        self._insert("species", {"code": V.as_text(code, "code"),
                                 "common_name": V.as_text(common_name, "common_name")})
        return code

    def add_probe(self, *, manufacturer: str | None = None, model: str | None = None,
                  n_channels: int | None = None, geometry: Any = None,
                  description: str | None = None) -> str:
        """Insert a probe; returns the generated probe_id.

        geometry is a dict / list (encoded as JSON) or JsonText (sent as written).
        """
        values: dict = {}
        _set(values, "manufacturer", V.as_text(manufacturer, "manufacturer"))
        _set(values, "model", V.as_text(model, "model"))
        _set(values, "n_channels", V.as_integer(n_channels, "n_channels"))
        _set(values, "geometry", geometry)
        _set(values, "description", V.as_text(description, "description"))
        return self._insert_returning("probe", values, "probe_id")

    def add_pipeline(self, *, name: str, description: str | None = None,
                     repo_url: str | None = None) -> str:
        """Insert a pipeline; returns the generated pipeline_id."""
        values = {"name": V.as_text(name, "name")}
        _set(values, "description", V.as_text(description, "description"))
        _set(values, "repo_url", V.as_text(repo_url, "repo_url"))
        return self._insert_returning("pipeline", values, "pipeline_id")

    def add_event_type(self, *, code: str, label: str) -> str:
        """Insert an event_type vocabulary row; returns code.

        For the schema owner only: design_docs/grants.sql withholds INSERT on
        lab.event_type from lab_rw, because every event type is one of the
        schema's detail tables and a new one arrives with a migration.
        """
        self._insert("event_type", {"code": V.as_text(code, "code"),
                                    "label": V.as_text(label, "label")})
        return code

    def add_artifact_role(self, *, code: str, label: str) -> str:
        """Insert an artifact_role vocabulary row; returns code."""
        self._insert("artifact_role", {"code": V.as_text(code, "code"),
                                       "label": V.as_text(label, "label")})
        return code

    def add_acquisition_system(self, *, code: str, label: str) -> str:
        """Insert an acquisition_system vocabulary row; returns code."""
        self._insert("acquisition_system", {"code": V.as_text(code, "code"),
                                            "label": V.as_text(label, "label")})
        return code

    # ------------------------------------------------------------------
    # Projects
    # ------------------------------------------------------------------
    def add_project(self, *, name: str, description: str | None = None, started_on: Any = None,
                    is_active: bool = True, created_by: str | None = None) -> str:
        """Insert a project (unique name); returns the generated project_id."""
        values = {"name": V.as_text(name, "name")}
        _set(values, "description", V.as_text(description, "description"))
        _set(values, "started_on", V.as_date(started_on, "started_on"))
        values["is_active"] = V.as_bool(is_active, "is_active")
        _set(values, "created_by", self._by(created_by, "created_by"))
        return self._insert_returning("project", values, "project_id")

    def add_project_member(self, *, project_id: str, person_id: str,
                           role: str | None = None) -> None:
        """Associate a person with a project (project_member edge)."""
        values = {"project_id": V.check_uuid(project_id, "project_id"),
                  "person_id": V.check_uuid(person_id, "person_id")}
        _set(values, "role", V.as_text(role, "role"))
        self._insert("project_member", values)

    def add_project_artifact(self, *, project_id: str, title: str, kind: str = "file",
                             content_type: str | None = None, uri: str | None = None,
                             storage_root_id: int | None = None,
                             relative_path: str | None = None, description: str | None = None,
                             created_by: str | None = None) -> str:
        """Attach a document to a project; returns project_artifact_id.

        kind="file" requires storage_root_id + relative_path (a NAS file);
        every other kind (google_doc / google_sheet / url / other) requires
        uri. The database CHECK enforces this.
        """
        V.check_member(kind, ("file", "google_doc", "google_sheet", "url", "other"), "kind")
        values = {"project_id": V.check_uuid(project_id, "project_id"),
                  "title": V.as_text(title, "title"), "kind": kind}
        _set(values, "content_type", V.as_text(content_type, "content_type"))
        _set(values, "uri", V.as_text(uri, "uri"))
        _set(values, "storage_root_id", V.as_integer(storage_root_id, "storage_root_id"))
        _set(values, "relative_path", V.as_text(relative_path, "relative_path"))
        _set(values, "description", V.as_text(description, "description"))
        _set(values, "created_by", self._by(created_by, "created_by"))
        return self._insert_returning("project_artifact", values, "project_artifact_id")

    # ------------------------------------------------------------------
    # Subjects and sessions
    # ------------------------------------------------------------------
    def add_subject(self, *, subject_id: str, project_id: str, species_code: str | None = None,
                    sex: str = "U", strain: str | None = None, genotype: str | None = None,
                    source: str | None = None, date_of_birth: Any = None,
                    notes: str | None = None, created_by: str | None = None) -> str:
        """Insert a subject (natural key subject_id); returns subject_id."""
        V.check_member(sex, ("M", "F", "U"), "sex")
        values = {"subject_id": V.as_text(subject_id, "subject_id"),
                  "project_id": V.check_uuid(project_id, "project_id"), "sex": sex}
        _set(values, "species_code", V.as_text(species_code, "species_code"))
        _set(values, "strain", V.as_text(strain, "strain"))
        _set(values, "genotype", V.as_text(genotype, "genotype"))
        _set(values, "source", V.as_text(source, "source"))
        _set(values, "date_of_birth", V.as_date(date_of_birth, "date_of_birth"))
        _set(values, "notes", V.as_text(notes, "notes"))
        _set(values, "created_by", self._by(created_by, "created_by"))
        self._insert("subject", values)
        return subject_id

    def add_session(self, *, subject_id: str, label: str, storage_root_id: int,
                    relative_path: str, session_id: str | None = None, started_at: Any = None,
                    ended_at: Any = None, rig: str | None = None, notes: str | None = None,
                    created_by: str | None = None) -> str:
        """Insert a session; returns its session_id.

        session_id= inserts it under a uuid the caller minted; by default
        the database generates one.
        """
        values = {"subject_id": V.as_text(subject_id, "subject_id"),
                  "label": V.as_text(label, "label"),
                  "storage_root_id": V.as_integer(storage_root_id, "storage_root_id"),
                  "relative_path": V.as_text(relative_path, "relative_path")}
        _set(values, "session_id", V.check_uuid(session_id, "session_id"))
        _set(values, "started_at", V.as_time(started_at, "started_at"))
        _set(values, "ended_at", V.as_time(ended_at, "ended_at"))
        _set(values, "rig", V.as_text(rig, "rig"))
        _set(values, "notes", V.as_text(notes, "notes"))
        _set(values, "created_by", self._by(created_by, "created_by"))
        return self._insert_returning("session", values, "session_id")

    def update_subject(self, subject_id: str, *, project_id: str | None = None,
                       species_code: str | None = None, sex: str | None = None,
                       strain: str | None = None, genotype: str | None = None,
                       source: str | None = None, date_of_birth: Any = None,
                       notes: str | None = None, clear: Any = None) -> None:
        """In-place update of a subject row (lab.row_history records the change).

        Only the arguments supplied are changed. clear= names columns to set
        to NULL, any of species_code, strain, genotype, source,
        date_of_birth, notes. The natural key subject_id is never changed
        here: renaming an animal is an administrator's lab.fn_rename_subject.
        """
        V.check_member(sex, ("M", "F", "U"), "sex")
        values: dict = {}
        _set(values, "project_id", V.check_uuid(project_id, "project_id"))
        _set(values, "species_code", V.as_text(species_code, "species_code"))
        _set(values, "sex", sex)
        _set(values, "strain", V.as_text(strain, "strain"))
        _set(values, "genotype", V.as_text(genotype, "genotype"))
        _set(values, "source", V.as_text(source, "source"))
        _set(values, "date_of_birth", V.as_date(date_of_birth, "date_of_birth"))
        _set(values, "notes", V.as_text(notes, "notes"))
        _apply_clear(values, clear, ("species_code", "strain", "genotype", "source",
                                     "date_of_birth", "notes"))
        # subject_id is a hand-typed natural key, so a typo would otherwise
        # update zero rows and report success.
        if self._update("subject", values, "subject_id",
                        V.as_text(subject_id, "subject_id")) == 0:
            raise CarasLabDBError("subjectNotFound", f"No subject with id {subject_id}.")

    def update_session(self, session_id: str, *, label: str | None = None,
                       storage_root_id: int | None = None, relative_path: str | None = None,
                       started_at: Any = None, ended_at: Any = None, rig: str | None = None,
                       notes: str | None = None, clear: Any = None) -> None:
        """In-place update of a session row (lab.row_history records the change).

        Only the arguments supplied are changed. clear= names columns to set
        to NULL, any of started_at, ended_at, rig, notes. The session_id and
        the owning subject_id are never changed.
        """
        values: dict = {}
        _set(values, "label", V.as_text(label, "label"))
        _set(values, "storage_root_id", V.as_integer(storage_root_id, "storage_root_id"))
        _set(values, "relative_path", V.as_text(relative_path, "relative_path"))
        _set(values, "started_at", V.as_time(started_at, "started_at"))
        _set(values, "ended_at", V.as_time(ended_at, "ended_at"))
        _set(values, "rig", V.as_text(rig, "rig"))
        _set(values, "notes", V.as_text(notes, "notes"))
        _apply_clear(values, clear, ("started_at", "ended_at", "rig", "notes"))
        if self._update("session", values, "session_id",
                        V.check_uuid(session_id, "session_id")) == 0:
            raise CarasLabDBError("sessionNotFound", f"No session with id {session_id}.")

    # ------------------------------------------------------------------
    # Retrieval
    # ------------------------------------------------------------------
    def get_persons(self, *, person_id: str | None = None, email: str | None = None,
                    full_name: str | None = None, is_active: bool | None = None) -> Rows:
        """People, ordered by full_name. email is matched without regard to case."""
        extra = []
        if V.is_provided(email):
            extra.append(("lower(email) = lower(%s)", [V.as_text(email, "email")]))
        return self._select_from(
            "person", {"person_id": V.check_uuid(person_id, "person_id"),
                       "full_name": V.as_text(full_name, "full_name"),
                       "is_active": V.as_bool(is_active, "is_active")},
            order_by="full_name, person_id", where=extra)

    def get_species(self) -> Rows:
        return self._select_from("species", order_by="code")

    def get_storage_roots(self) -> Rows:
        return self._select_from("storage_root", order_by="root_id")

    def get_probes(self, *, probe_id: str | None = None) -> Rows:
        return self._select_from("probe", {"probe_id": V.check_uuid(probe_id, "probe_id")},
                                 order_by="probe_id")

    def get_pipelines(self, *, pipeline_id: str | None = None, name: str | None = None) -> Rows:
        return self._select_from(
            "pipeline", {"pipeline_id": V.check_uuid(pipeline_id, "pipeline_id"),
                         "name": V.as_text(name, "name")}, order_by="name")

    def get_event_types(self) -> Rows:
        return self._select_from("event_type", order_by="code")

    def get_artifact_roles(self) -> Rows:
        return self._select_from("artifact_role", order_by="code")

    def get_acquisition_systems(self) -> Rows:
        return self._select_from("acquisition_system", order_by="code")

    def get_projects(self, *, project_id: str | None = None, name: str | None = None,
                     is_active: bool | None = None, tags: Any = None, any_tags: Any = None,
                     not_tags: Any = None) -> Rows:
        """Projects, ordered by name. tags / any_tags / not_tags filter on current tags."""
        return self._select_from(
            "project", {"project_id": V.check_uuid(project_id, "project_id"),
                        "name": V.as_text(name, "name"),
                        "is_active": V.as_bool(is_active, "is_active")},
            order_by="name", where=self._tag_where("project", tags, any_tags, not_tags))

    def get_project_members(self, *, project_id: str | None = None,
                            person_id: str | None = None) -> Rows:
        return self._select_from(
            "project_member", {"project_id": V.check_uuid(project_id, "project_id"),
                               "person_id": V.check_uuid(person_id, "person_id")},
            order_by="project_id, person_id")

    def get_project_artifacts(self, *, project_artifact_id: str | None = None,
                              project_id: str | None = None, kind: str | None = None) -> Rows:
        """Project-level documents (files and links)."""
        return self._select_from(
            "project_artifact",
            {"project_artifact_id": V.check_uuid(project_artifact_id, "project_artifact_id"),
             "project_id": V.check_uuid(project_id, "project_id"),
             "kind": V.as_text(kind, "kind")},
            order_by="project_id, created_at, project_artifact_id")

    def get_project_badge(self, project_id: str, *, file: Any = None) -> str:
        """A project's badge: its picture, as SVG text, exactly as the database stores it.

        The database draws every project's badge when the project is created
        (lab.project_badge). file= also writes the text to that path, byte for
        byte (an existing file is replaced). The badge is not an identifier:
        two projects may share a design. Errors: "projectNotFound".
        """
        checked = V.check_uuid(project_id, "project_id")
        if checked is None:
            raise V.invalid("project_id is required.")
        rows = self._fetch(f"SELECT svg FROM {self._t('project_badge')} WHERE project_id = %s::uuid",
                           [checked])
        if not rows:
            raise CarasLabDBError("projectNotFound", f"No project with id {project_id}.")
        svg = rows[0]["svg"]
        if V.is_provided(file):
            with open(file, "wb") as handle:
                handle.write(svg.encode("utf-8"))
        return svg

    def get_subjects(self, *, subject_id: str | None = None, project_id: str | None = None,
                     species_code: str | None = None, sex: str | None = None,
                     tags: Any = None, any_tags: Any = None, not_tags: Any = None) -> Rows:
        """Subjects, ordered by subject_id. tags / any_tags / not_tags filter on current tags."""
        return self._select_from(
            "subject", {"subject_id": V.as_text(subject_id, "subject_id"),
                        "project_id": V.check_uuid(project_id, "project_id"),
                        "species_code": V.as_text(species_code, "species_code"),
                        "sex": V.as_text(sex, "sex")},
            order_by="subject_id", where=self._tag_where("subject", tags, any_tags, not_tags))

    def get_subject_current(self, *, subject_id: str | None = None) -> Rows:
        """The subject dimension with each animal's latest weight and endpoint (a view)."""
        return self._select_from("subject_current",
                                 {"subject_id": V.as_text(subject_id, "subject_id")},
                                 order_by="subject_id")

    def get_sessions(self, *, session_id: str | None = None, subject_id: str | None = None,
                     label: str | None = None, storage_root_id: int | None = None,
                     relative_path: str | None = None, tags: Any = None, any_tags: Any = None,
                     not_tags: Any = None) -> Rows:
        """Sessions, ordered by subject_id, label.

        relative_path is compared as the database writes it
        (lab.fn_normalized_path: 'S1\\s1' and 'S1/s1/' find 'S1/s1').
        """
        where = self._tag_where("session", tags, any_tags, not_tags)
        relative_path = V.as_text(relative_path, "relative_path")
        if relative_path is not None:
            where.append((f"relative_path = {self._t('fn_normalized_path')}(%s)",
                          [relative_path]))
        return self._select_from(
            "session", {"session_id": V.check_uuid(session_id, "session_id"),
                        "subject_id": V.as_text(subject_id, "subject_id"),
                        "label": V.as_text(label, "label"),
                        "storage_root_id": V.as_integer(storage_root_id, "storage_root_id")},
            order_by="subject_id, label", where=where)
