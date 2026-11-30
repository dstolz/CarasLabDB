function updateProject(obj, projectId, opts)
%UPDATEPROJECT In-place update of a project row.
%
%   updateProject(db, projectId, Name=Value) updates the columns of
%   lab.project for the given project_id (uuid). Projects are part of the
%   schema's mutable layer, like subjects and sessions, so a change is an
%   ordinary UPDATE. The database records the previous row, the new row and
%   the login that changed it in lab.row_history.
%
%   Only the arguments you supply are changed; omitted ones are left untouched
%   (they are not set to NULL -- use Clear= for that). The primary key
%   project_id is never changed, and neither is who created the project.
%
%   Who works on the project and its documents are rows of their own: see
%   addProjectMember, updateProjectMember, removeProjectMember,
%   addProjectArtifact, updateProjectArtifact and removeProjectArtifact.
%
%   Name=Value:
%       Name        - project name (unique)
%       Description - what the project is about
%       ProtocolIds - the approvals the work is done under (animal-use
%                     protocol, biosafety registration, ...), as written on
%                     them; several are separated by commas
%       StartedOn   - datetime (date part is stored)
%       IsActive    - false for a project that is finished: it is then no
%                     longer offered for new subjects
%       Notes       - free text
%       Clear       - database column names to set to NULL, any of
%                     "description", "protocol_ids", "started_on", "notes".
%                     (name and is_active cannot be NULL.) A column cannot be
%                     both cleared and set: that raises CarasLabDB:clearAndSet.
%
%   Example:
%       db.updateProject(pid, ProtocolIds="R-JAN-25-03", Notes="renewed");
%       db.updateProject(pid, IsActive=false);
%       db.updateProject(pid, Clear="notes");
%
%   See also CARASLABDB, ADDPROJECT, GETPROJECTS, UPDATEPROJECTARTIFACT,
%   UPDATESUBJECT.

    arguments
        obj (1,1) CarasLabDB
        projectId (1,1) string
        opts.Name (1,1) string = string(missing)
        opts.Description (1,1) string = string(missing)
        opts.ProtocolIds (1,1) string = string(missing)
        opts.StartedOn (1,1) datetime = NaT
        opts.IsActive logical {mustBeScalarOrEmpty} = []
        opts.Notes (1,1) string = string(missing)
        opts.Clear (1,:) string = strings(1, 0)
    end

    if ~ismissing(opts.Name) && strlength(strtrim(opts.Name)) == 0
        error("CarasLabDB:invalidValue", "Name cannot be blank.");
    end

    s = struct();
    s = obj.pSet(s, "name", opts.Name);
    s = obj.pSet(s, "description", opts.Description);
    s = obj.pSet(s, "protocol_ids", opts.ProtocolIds);
    if obj.pIsProvided(opts.StartedOn)
        s.started_on = string(opts.StartedOn, "yyyy-MM-dd");
    end
    s = obj.pSet(s, "is_active", opts.IsActive);
    s = obj.pSet(s, "notes", opts.Notes);
    % Clear= names columns; pApplyClear admits only this fixed list of the
    % nullable ones, so the names never reach the SQL as caller text.
    s = obj.pApplyClear(s, opts.Clear, ["description", "protocol_ids", "started_on", "notes"]);

    % A wrong project_id would otherwise update zero rows and report success;
    % RETURNING reports the row count.
    n = obj.pUpdate(obj.pT("project"), s, "project_id = " + obj.sqlLiteral(projectId), "project_id");
    if n == 0
        error("CarasLabDB:projectNotFound", "No project with id %s.", projectId);
    end
end
