function updateProjectArtifact(obj, projectArtifactId, opts)
%UPDATEPROJECTARTIFACT In-place update of a project document or link.
%
%   updateProjectArtifact(db, projectArtifactId, Name=Value) updates the
%   lab.project_artifact row with the given id (uuid): a document, log or
%   link attached to a project. These rows are part of the schema's mutable
%   layer, so a change is an ordinary UPDATE; the database records the
%   previous row, the new row and the login that changed it in
%   lab.row_history.
%
%   Only the arguments you supply are changed; omitted ones are left untouched
%   (they are not set to NULL -- use Clear= for that). The id, the project
%   the row belongs to and who created it are never changed.
%
%   Name=Value:
%       Title         - what the document is called
%       Kind          - "file" | "google_doc" | "google_sheet" | "url" | "other"
%       ContentType   - file type: "pdf", "xlsx", ...
%       Uri           - the link, for every kind but "file"
%       StorageRootId - storage root id (integer), for kind "file"
%       RelativePath  - path relative to the storage root, for kind "file"
%       Description   - free text
%       Clear         - database column names to set to NULL, any of
%                       "content_type", "uri", "storage_root_id",
%                       "relative_path", "description". A column cannot be
%                       both cleared and set: that raises CarasLabDB:clearAndSet.
%
%   A "file" is located by StorageRootId and RelativePath and has no Uri;
%   every other kind is located by Uri and has neither. The database's CHECK
%   holds the row to that, so changing the kind between the two takes the
%   new location and a Clear of the old one in the same call:
%       db.updateProjectArtifact(id, Kind="url", Uri="https://...", ...
%           Clear=["storage_root_id", "relative_path"]);
%
%   Example:
%       db.updateProjectArtifact(id, Title="Surgery log 2026", Uri=newLink);
%
%   See also CARASLABDB, ADDPROJECTARTIFACT, REMOVEPROJECTARTIFACT,
%   GETPROJECTARTIFACTS, UPDATEPROJECT.

    arguments
        obj (1,1) CarasLabDB
        projectArtifactId (1,1) string
        opts.Title (1,1) string = string(missing)
        opts.Kind (1,1) string = string(missing)
        opts.ContentType (1,1) string = string(missing)
        opts.Uri (1,1) string = string(missing)
        opts.StorageRootId double {mustBeInteger, mustBeScalarOrEmpty} = []
        opts.RelativePath (1,1) string = string(missing)
        opts.Description (1,1) string = string(missing)
        opts.Clear (1,:) string = strings(1, 0)
    end

    obj.pCheckMember(opts.Kind, ["file", "google_doc", "google_sheet", "url", "other"], "Kind");
    if ~ismissing(opts.Title) && strlength(strtrim(opts.Title)) == 0
        error("CarasLabDB:invalidValue", "Title cannot be blank.");
    end

    s = struct();
    s = obj.pSet(s, "title", opts.Title);
    s = obj.pSet(s, "kind", opts.Kind);
    s = obj.pSet(s, "content_type", opts.ContentType);
    s = obj.pSet(s, "uri", opts.Uri);
    s = obj.pSet(s, "storage_root_id", opts.StorageRootId);
    s = obj.pSet(s, "relative_path", opts.RelativePath);
    s = obj.pSet(s, "description", opts.Description);
    % Clear= names columns; pApplyClear admits only this fixed list of the
    % nullable ones, so the names never reach the SQL as caller text.
    s = obj.pApplyClear(s, opts.Clear, ...
        ["content_type", "uri", "storage_root_id", "relative_path", "description"]);

    n = obj.pUpdate(obj.pT("project_artifact"), s, ...
        "project_artifact_id = " + obj.sqlLiteral(projectArtifactId), "project_artifact_id");
    if n == 0
        error("CarasLabDB:projectArtifactNotFound", ...
            "No project document with id %s.", projectArtifactId);
    end
end
