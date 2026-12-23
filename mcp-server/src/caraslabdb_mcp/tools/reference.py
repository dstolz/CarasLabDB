"""Reference/lookup table tools -- small, static, rarely-changing vocab tables.

These tables are short enough that the default limit is unlikely to bite, but
they take the same `limit` and return the same envelope as every other tool:
a caller should never have to know which tables are "small" to know whether
it saw all the rows.
"""

from typing import Optional

from .. import db
from . import READ_ONLY, OptText


def register(app):
    @app.tool(annotations=READ_ONLY)
    def get_species(limit: int = db.DEFAULT_LIMIT) -> dict:
        """List all species reference rows (code, common_name), ordered by code.

        Returns {"row_count", "limit", "truncated", "rows"}; `truncated` true
        means more rows exist than were returned (raise `limit`, max 1000).
        """
        return db.select_from("lab.species", {}, limit=limit)

    @app.tool(annotations=READ_ONLY)
    def get_storage_roots(limit: int = db.DEFAULT_LIMIT) -> dict:
        """List all NAS storage roots (root_id, name, description), ordered by root_id.

        Returns {"row_count", "limit", "truncated", "rows"}; `truncated` true
        means more rows exist than were returned (raise `limit`, max 1000).
        """
        return db.select_from("lab.storage_root", {}, limit=limit)

    @app.tool(annotations=READ_ONLY)
    def get_probes(
        probe_id: OptText = None,
        limit: int = db.DEFAULT_LIMIT,
    ) -> dict:
        """List probes, optionally filtered by probe_id; ordered by probe_id.

        probe_id left out (or null) is not applied as a filter -- it never
        means "IS NULL". Returns {"row_count", "limit", "truncated", "rows"};
        `truncated` true means more rows matched than were returned.
        """
        return db.select_from("lab.probe", {"probe_id": probe_id}, limit=limit)

    @app.tool(annotations=READ_ONLY)
    def get_viruses(
        name: OptText = None,
        is_active: Optional[bool] = None,
        limit: int = db.DEFAULT_LIMIT,
    ) -> dict:
        """List the viruses the lab uses (lab.virus), ordered by name.

        Each row: virus_id, name (as written), notes, is_active (false: retired,
        no longer used), created_at, created_by, created_login. Only a list of
        names: no other table refers to it.

        name is matched exactly, case included. A filter left out (or null)
        is not applied -- it never means "IS NULL". Returns {"row_count",
        "limit", "truncated", "rows"}; `truncated` true means more rows matched
        than were returned (raise `limit`, max 1000).
        """
        return db.select_from("lab.virus", {"name": name, "is_active": is_active}, limit=limit)

    @app.tool(annotations=READ_ONLY)
    def get_rigs(
        name: OptText = None,
        is_active: Optional[bool] = None,
        limit: int = db.DEFAULT_LIMIT,
    ) -> dict:
        """List the lab's experimental rigs (lab.rig), ordered by name.

        Each row: rig_id, name (as written), notes, is_active (false: retired),
        created_at, created_by, created_login. Only a list of names: the `rig`
        of a session or another record is free text that no row here need
        match.

        name is matched exactly, case included. A filter left out (or null)
        is not applied -- it never means "IS NULL". Returns {"row_count",
        "limit", "truncated", "rows"}; `truncated` true means more rows matched
        than were returned (raise `limit`, max 1000).
        """
        return db.select_from("lab.rig", {"name": name, "is_active": is_active}, limit=limit)

    @app.tool(annotations=READ_ONLY)
    def get_pipelines(
        pipeline_id: OptText = None,
        name: OptText = None,
        limit: int = db.DEFAULT_LIMIT,
    ) -> dict:
        """List analysis pipelines, optionally filtered by pipeline_id or name.

        name is matched exactly, case included. A filter left out (or null)
        is not applied -- it never means "IS NULL". Ordered by name. Returns
        {"row_count", "limit", "truncated", "rows"}; `truncated` true means
        more rows matched than were returned.
        """
        return db.select_from("lab.pipeline", {
            "pipeline_id": pipeline_id, "name": name,
        }, limit=limit)

    @app.tool(annotations=READ_ONLY)
    def get_event_types(limit: int = db.DEFAULT_LIMIT) -> dict:
        """List the 9 known event type codes/labels (birth, surgery, recording, ...).

        Ordered by code. Returns {"row_count", "limit", "truncated", "rows"};
        `truncated` true means more rows exist than were returned (raise
        `limit`, max 1000).
        """
        return db.select_from("lab.event_type", {}, limit=limit)

    @app.tool(annotations=READ_ONLY)
    def get_artifact_roles(limit: int = db.DEFAULT_LIMIT) -> dict:
        """List artifact role codes/labels (raw, spikes, lfp, waveforms, ...).

        Ordered by code. Returns {"row_count", "limit", "truncated", "rows"};
        `truncated` true means more rows exist than were returned (raise
        `limit`, max 1000).
        """
        return db.select_from("lab.artifact_role", {}, limit=limit)

    @app.tool(annotations=READ_ONLY)
    def get_acquisition_systems(limit: int = db.DEFAULT_LIMIT) -> dict:
        """List acquisition system codes/labels (intan_rhx, open_ephys, ...).

        Ordered by code. Returns {"row_count", "limit", "truncated", "rows"};
        `truncated` true means more rows exist than were returned (raise
        `limit`, max 1000).
        """
        return db.select_from("lab.acquisition_system", {}, limit=limit)
