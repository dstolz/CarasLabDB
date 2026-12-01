function showProjectEditor(obj, mode, projectId)
%SHOWPROJECTEDITOR Add a project, or edit one: its details, its people and its links.
%
%   showProjectEditor(obj, "add", "")           toolbar "Add Project", Ctrl+Shift+P
%   showProjectEditor(obj, "edit", projectId)   Edit (Ctrl+D) on the Projects tab
%
%   One window holds everything the database keeps about a project:
%
%     Details    name, protocol IDs (the approvals the work is done under, as
%                written on them; several separated by commas), the day it
%                started, whether it is active (offered for new subjects),
%                description and notes: the columns of lab.project.
%     People     who works on the project, each with a role (PI, lead,
%                experimenter, analyst, ... -- free text): lab.project_member.
%     Links      the project's documents and logs: a web link, a Google Doc
%                or Sheet, or a file on lab storage (storage root + relative
%                path), each with a title and a description:
%                lab.project_artifact.
%
%   Projects are part of the schema's mutable layer, so everything here is
%   changed in place; the database keeps the previous row and the login that
%   changed it in lab.row_history. What writes, and when:
%
%     Save details (Ctrl+S)  adds the project (CarasLabDB.addProject) or
%                writes the details that were changed (updateProject). An
%                edit first lists each changed field with its old and new
%                value (CarasLabDBApp.confirmChanges). A field that held a
%                value and is emptied is cleared; Name cannot be.
%     Set        adds the chosen person (addProjectMember), or changes the
%                role of one who is on the project already (updateProjectMember,
%                confirmed like any edit).
%     Save link  adds the link in the boxes (addProjectArtifact), or writes
%                what was changed in the one that was selected in the list
%                (updateProjectArtifact, confirmed). New (Ctrl+N) empties the
%                boxes for another link.
%     Remove     takes the chosen person or link off the project, after a
%                confirmation (removeProjectMember / removeProjectArtifact).
%                The document a link points at is not touched.
%
%   Nothing is written by typing, by Enter in a text box or when a box loses
%   focus. A new project has no people or links until its details are saved;
%   the window then stays open for them. Open (Ctrl+O) shows a link in the
%   web browser (http and https links only; any other location is shown as
%   text). Closing with details or a link typed but not saved asks first.
%   A refusal by the database (a name that exists already, a path that is not
%   relative) is shown as an alert with the database's message, and nothing
%   typed is lost.
%
%   Anything else about a project -- there is no column for it -- is a tag
%   (Ctrl+T) or a variable (Ctrl+L) on its row of the Projects tab.
%
%   See also CARASLABDB/ADDPROJECT, CARASLABDB/UPDATEPROJECT,
%   CARASLABDB/ADDPROJECTMEMBER, CARASLABDB/ADDPROJECTARTIFACT,
%   CARASLABDBAPP/FIELDCHANGE, CARASLABDBAPP/CONFIRMCHANGES,
%   CARASLABDBAPP/SHOWSHORTCUTHELP.

    arguments
        obj (1,1) CarasLabDBApp
        mode (1,1) string {mustBeMember(mode, ["add", "edit"])}
        projectId (1,1) string = ""
    end

    db = obj.Db;
    pid = "";                           % "" until the project exists
    if mode == "edit"
        if strlength(projectId) == 0, return; end
        try
            row = db.getProjects(ProjectId = projectId);
        catch ME
            uialert(obj.Fig, string(ME.message), "Load project failed");
            return
        end
        if height(row) == 0
            uialert(obj.Fig, "Project not found: " + projectId, "Edit project");
            return
        end
        pid = projectId;
    end

    % ---- state shared with the nested callbacks ---------------------------
    NONE     = "-";                     % picker entry "nothing chosen" (never an id)
    specs    = local_specs();           % the details; Value = what the database holds
    people   = local_noPeople();        % every person: Id, Name, Active
    members  = local_noMembers();       % the project's people: Id, Name, Role, Since
    links    = local_noLinks();         % the project's links
    roots    = local_roots(db);         % storage roots: Id (text), Name
    linkId   = "";                      % the link shown in the boxes ("" = a new one)
    lastList = "";                      % "people" | "links": what Delete acts on
    changed  = false;                   % something was written: refresh the main table
    busy     = false;                   % a save is running

    % ---- window -----------------------------------------------------------
    f = uifigure("Name", "Project · new", ...
        "Position", local_center(1100, 660), "WindowStyle", "modal", ...
        "KeyPressFcn", @(~,e) onKey(e), "CloseRequestFcn", @(~,~) onClose());
    g = uigridlayout(f, [3 1]);
    g.RowHeight = {22, '1x', 30};
    g.ColumnWidth = {'1x'};
    g.Padding = [10 10 10 10];
    g.RowSpacing = 6;

    header = uilabel(g, "Text", "New project", "FontWeight", "bold");

    body = uigridlayout(g, [1 2]);
    body.ColumnWidth = {'1x', '1.5x'};
    body.Padding = [0 0 0 0];
    body.ColumnSpacing = 8;

    % ---- details ----------------------------------------------------------
    dp = uipanel(body, "Title", "Details");
    dg = uigridlayout(dp, [7 2]);
    dg.RowHeight = {28, 28, 28, 28, '1x', '1x', 30};
    dg.ColumnWidth = {86, '1x'};
    dg.RowSpacing = 6;
    dg.Padding = [8 8 8 8];

    uilabel(dg, "Text", "Name", "HorizontalAlignment", "right");
    nameEd = uieditfield(dg, "text", "Placeholder", "unique project name", ...
        "Tooltip", "The project's name; no two projects share one");
    uilabel(dg, "Text", "Protocol IDs", "HorizontalAlignment", "right");
    protoEd = uieditfield(dg, "text", "Placeholder", "e.g. R-JAN-25-03, IBC-1187", ...
        "Tooltip", "The approvals the work is done under (animal-use protocol, " + ...
            "biosafety registration), as written on them; several separated by commas");
    uilabel(dg, "Text", "Started on", "HorizontalAlignment", "right");
    startDp = uidatepicker(dg, "Tooltip", "The day the project started (may be left empty)");
    uilabel(dg, "Text", "Active", "HorizontalAlignment", "right");
    activeCb = uicheckbox(dg, "Text", "offered for new subjects", "Value", true, ...
        "Tooltip", "Untick when the project is finished: it stays in the database " + ...
            "and is no longer offered when a subject is added");
    uilabel(dg, "Text", "Description", "HorizontalAlignment", "right", "VerticalAlignment", "top");
    descTa = uitextarea(dg, "Tooltip", "What the project is about");
    uilabel(dg, "Text", "Notes", "HorizontalAlignment", "right", "VerticalAlignment", "top");
    notesTa = uitextarea(dg, "Tooltip", "Anything else worth keeping with the project");
    uilabel(dg, "Text", "");
    sg = uigridlayout(dg, [1 2]);
    sg.ColumnWidth = {'1x', 110};
    sg.Padding = [0 0 0 0];
    uilabel(sg, "Text", "");
    uibutton(sg, "Text", "Save details", "Tooltip", "Save the project's details (Ctrl+S)", ...
        "ButtonPushedFcn", @(~,~) onSaveDetails());

    % ---- people | links ---------------------------------------------------
    rg = uigridlayout(body, [2 1]);
    rg.RowHeight = {'1x', '1.25x'};
    rg.Padding = [0 0 0 0];
    rg.RowSpacing = 8;

    pp = uipanel(rg, "Title", "People: who works on the project");
    pg = uigridlayout(pp, [2 1]);
    pg.RowHeight = {'1x', 28};
    pg.RowSpacing = 6;
    pg.Padding = [8 8 8 8];
    memberTbl = uitable(pg, "RowName", {}, "ColumnSortable", false, ...
        "SelectionType", "row", "Multiselect", "off", ...
        "CellSelectionCallback", @(~,e) onPickMember(e));
    memberTbl.ColumnWidth = {'1x', '1x', 150};
    pr = uigridlayout(pg, [1 4]);
    pr.ColumnWidth = {'1x', 150, 60, 80};
    pr.Padding = [0 0 0 0];
    pr.ColumnSpacing = 4;
    personDd = uidropdown(pr, "Items", {'(choose a person)'}, "ItemsData", {char(NONE)}, ...
        "Value", char(NONE), ...
        "Tooltip", "The person to add, or whose role to change. Selecting a row of the list chooses them.", ...
        "ValueChangedFcn", @(~,~) onPerson());
    % No callback on the role box: a box also commits when it loses focus,
    % so a write there could save a role the user did not confirm.
    roleDd = uidropdown(pr, "Editable", "on", "Items", cellstr(local_usualRoles()), "Value", '', ...
        "Tooltip", "Their role on the project: pick one or type one (may be left empty)");
    setBtn = uibutton(pr, "Text", "Set", ...
        "Tooltip", "Add the person to the project, or change their role", ...
        "ButtonPushedFcn", @(~,~) onSetMember());
    rmMemberBtn = uibutton(pr, "Text", "Remove", ...
        "Tooltip", "Take the chosen person off the project (Delete; asks first)", ...
        "ButtonPushedFcn", @(~,~) onRemoveMember());

    lp = uipanel(rg, "Title", "Links and files: protocols, logs, documents");
    lg = uigridlayout(lp, [4 1]);
    lg.RowHeight = {'1x', 28, 28, 28};
    lg.RowSpacing = 6;
    lg.Padding = [8 8 8 8];
    linkTbl = uitable(lg, "RowName", {}, "ColumnSortable", false, ...
        "SelectionType", "row", "Multiselect", "off", ...
        "CellSelectionCallback", @(~,e) onPickLink(e));
    linkTbl.ColumnWidth = {'1x', 130, '2x', '1x'};
    la = uigridlayout(lg, [1 3]);
    la.ColumnWidth = {'1x', 150, 150};
    la.Padding = [0 0 0 0];
    la.ColumnSpacing = 4;
    titleEd = uieditfield(la, "text", "Placeholder", "title, e.g. Surgery log", ...
        "Tooltip", "What the document is called");
    kindDd = uidropdown(la, "Items", cellstr(local_kindLabels()), ...
        "ItemsData", cellstr(local_kinds()), "Value", 'url', ...
        "Tooltip", "What kind of document it is. A file on lab storage is found by " + ...
            "its storage root and path; everything else by its link.", ...
        "ValueChangedFcn", @(~,~) onKind());
    rootDd = uidropdown(la, "Items", cellstr(["(storage root)"; roots.Name]), ...
        "ItemsData", cellstr([NONE; roots.Id]), "Value", char(NONE), ...
        "Tooltip", "The storage root a file is on (files on lab storage only)");
    lb = uigridlayout(lg, [1 2]);
    lb.ColumnWidth = {'1.6x', '1x'};
    lb.Padding = [0 0 0 0];
    lb.ColumnSpacing = 4;
    locEd = uieditfield(lb, "text", "Placeholder", "https://…", ...
        "Tooltip", "Where it is: the link, or for a file its path below the storage root");
    linkDescEd = uieditfield(lb, "text", "Placeholder", "description (optional)", ...
        "Tooltip", "What the document holds");
    lc = uigridlayout(lg, [1 5]);
    lc.ColumnWidth = {'1x', 60, 90, 60, 80};
    lc.Padding = [0 0 0 0];
    lc.ColumnSpacing = 4;
    linkHint = uilabel(lc, "Text", "", "FontColor", [0.35 0.35 0.35]);
    newLinkBtn = uibutton(lc, "Text", "New", ...
        "Tooltip", "Empty the boxes for another link (Ctrl+N)", ...
        "ButtonPushedFcn", @(~,~) onNewLink());
    saveLinkBtn = uibutton(lc, "Text", "Save link", ...
        "Tooltip", "Add the link in the boxes, or save the changes to the selected one", ...
        "ButtonPushedFcn", @(~,~) onSaveLink());
    openBtn = uibutton(lc, "Text", "Open", ...
        "Tooltip", "Open the link in the web browser (Ctrl+O)", ...
        "ButtonPushedFcn", @(~,~) onOpenLink());
    rmLinkBtn = uibutton(lc, "Text", "Remove", ...
        "Tooltip", "Take the link off the project (Delete; asks first). The document is not touched.", ...
        "ButtonPushedFcn", @(~,~) onRemoveLink());

    % Everything that needs the project to exist.
    listControls = [memberTbl, personDd, roleDd, setBtn, rmMemberBtn, linkTbl, titleEd, ...
        kindDd, locEd, linkDescEd, newLinkBtn, saveLinkBtn, openBtn, rmLinkBtn];

    foot = uigridlayout(g, [1 3]);
    foot.ColumnWidth = {'1x', 80, 90};
    foot.Padding = [0 0 0 0];
    status = uilabel(foot, "Text", "");
    uibutton(foot, "Text", "Help", "Tooltip", "Keyboard shortcuts (Ctrl+?)", ...
        "ButtonPushedFcn", @(~,~) CarasLabDBApp.showShortcutHelp(f, "project"));
    uibutton(foot, "Text", "Close", "Tooltip", "Close (Esc)", ...
        "ButtonPushedFcn", @(~,~) onClose());

    reloadAll();
    if strlength(pid) == 0
        status.Text = "Type the details and press Save details; people and links can then be added.";
    end
    try
        focus(nameEd);
    catch
    end

    uiwait(f);
    if isvalid(f), delete(f); end
    if changed
        obj.refreshActiveTab();
    end
    return

    % ---- nested: keys, closing ------------------------------------------
    function onKey(e)
        %ONKEY Shortcuts while a list or a button has focus (a uifigure does
        %   not forward keys while a text box has focus).
        mods = string(e.Modifier);
        ctrl = any(mods == "control") || any(mods == "command");
        key  = string(e.Key);
        if ctrl && (ismember(key, ["slash", "questionmark", "help"]) || ...
                string(e.Character) == "?")
            CarasLabDBApp.showShortcutHelp(f, "project");
        elseif key == "escape"
            onClose();
        elseif key == "s" && ctrl
            onSaveDetails();
        elseif key == "n" && ctrl
            onNewLink();
        elseif key == "o" && ctrl
            onOpenLink();
        elseif key == "r" && ctrl
            onReload();
        elseif key == "delete"
            if lastList == "people"
                onRemoveMember();
            elseif lastList == "links"
                onRemoveLink();
            end
        end
    end

    function onClose()
        %ONCLOSE Close, unless something typed has not been saved and the user goes back.
        unsaved = strings(1, 0);
        if detailsDirty()
            unsaved(end+1) = "the project's details (Save details)";
        end
        if linkDirty()
            unsaved(end+1) = "the link in the boxes (Save link)";
        end
        if ~isempty(unsaved)
            answer = uiconfirm(f, "Typed but not saved: " + strjoin(unsaved, ", and ") + "." + ...
                newline + newline + "Close anyway? What was typed is then discarded.", ...
                "Close project", "Options", {'Close anyway', 'Go back'}, ...
                "DefaultOption", 2, "CancelOption", 2, "Icon", "warning");
            if ~strcmp(answer, 'Close anyway')
                return
            end
        end
        uiresume(f);
    end

    % ---- nested: loading --------------------------------------------------
    function onReload()
        %ONRELOAD Ctrl+R: show what the database holds now.
        %   Not while something typed is unsaved: a reload would discard it.
        if detailsDirty() || linkDirty()
            status.Text = "Not reloaded: something typed has not been saved yet.";
            return
        end
        reloadAll();
        status.Text = "Reloaded from the database.";
    end

    function reloadAll()
        %RELOADALL Show what the database holds: details, people and links.
        exists = strlength(pid) > 0;
        if exists
            if ~reloadDetails()
                return
            end
            try
                people = local_people(db);
            catch loadErr
                uialert(f, string(loadErr.message), "Load people failed");
                return
            end
            reloadMembers(string(personDd.Value));
            reloadLinks(linkId);
        else
            showDetails();
            memberTbl.Data = local_memberTable(members);
            linkTbl.Data = local_linkTable(links, roots);
            showLink(0);
        end
        set(listControls, "Enable", local_onOff(exists));
        onKind();
    end

    function ok = reloadDetails()
        %RELOADDETAILS Re-read the project's row into the Details boxes and the title.
        %   The people and the link boxes are left as they are.
        ok = false;
        try
            R = db.getProjects(ProjectId = pid);
        catch loadErr
            uialert(f, string(loadErr.message), "Load project failed");
            return
        end
        if height(R) == 0
            uialert(f, "Project " + pid + " is no longer in the database.", "Load project failed");
            return
        end
        specs = local_fill(specs, R);
        showDetails();
        f.Name = "Project · " + string(local_value(specs, "Name"));
        header.Text = char(CarasLabDBApp.describeRow(db, "project", pid));
        header.Tooltip = header.Text;
        ok = true;
    end

    function showDetails()
        %SHOWDETAILS Put the stored details (specs.Value) into the boxes.
        nameEd.Value   = char(local_shown(local_value(specs, "Name")));
        protoEd.Value  = char(local_shown(local_value(specs, "ProtocolIds")));
        startDp.Value  = local_value(specs, "StartedOn");
        activeCb.Value = local_value(specs, "IsActive");
        descTa.Value   = cellstr(splitlines(local_shown(local_value(specs, "Description"))));
        notesTa.Value  = cellstr(splitlines(local_shown(local_value(specs, "Notes"))));
    end

    function vals = readDetails()
        %READDETAILS The details as typed, keyed like the specs.
        vals = struct();
        vals.Name        = strtrim(string(nameEd.Value));
        vals.ProtocolIds = strtrim(string(protoEd.Value));
        d = startDp.Value;
        if isempty(d)
            d = NaT;
        end
        vals.StartedOn   = d;
        vals.IsActive    = logical(activeCb.Value);
        vals.Description = strtrim(strjoin(string(descTa.Value), newline));
        vals.Notes       = strtrim(strjoin(string(notesTa.Value), newline));
    end

    function [args, clearCols, changes] = detailChanges()
        %DETAILCHANGES What Save details would write (CarasLabDBApp.fieldChange decides).
        %   ARGS are Name=Value arguments for addProject / updateProject,
        %   CLEARCOLS the columns emptied (updateProject's Clear=) and
        %   CHANGES what an edit alters, as shown to the user. Emptying the
        %   name is an error that says so.
        isEdit = strlength(pid) > 0;
        vals = readDetails();
        args = {};
        clearCols = strings(1, 0);
        changes = struct("Label", {}, "Old", {}, "New", {});
        for i = 1:numel(specs)
            sp = specs(i);
            raw = vals.(char(sp.Key));
            [action, v] = CarasLabDBApp.fieldChange(sp, raw, isEdit, ...
                DateOnly=(sp.Key == "StartedOn"));
            if action == "set"
                args(end+1:end+2) = {char(sp.Key), v};
                newText = CarasLabDBApp.formatValue(raw);
            elseif action == "clear"
                if sp.Key == "Name"
                    error("CarasLabDBApp:requiredField", "Name is required and cannot be cleared.");
                end
                clearCols(end+1) = sp.Col; %#ok<AGROW>
                newText = "(cleared)";
            else
                continue
            end
            if isEdit
                changes(end+1) = struct("Label", sp.Label, ...
                    "Old", CarasLabDBApp.formatValue(sp.Value), "New", newText); %#ok<AGROW>
            end
        end
    end

    function tf = detailsDirty()
        %DETAILSDIRTY Whether details were typed that Save details has not written.
        %   For a project that does not exist yet the Active box does not
        %   count: it has a value before anything is typed.
        try
            [a, c] = detailChanges();
        catch
            tf = true;                  % the name was emptied
            return
        end
        if strlength(pid) == 0
            a = a(1:2:end);
            a = a(~strcmp(a, 'IsActive'));
        end
        tf = ~isempty(a) || ~isempty(c);
    end

    % ---- nested: details --------------------------------------------------
    function saved = onSaveDetails()
        %ONSAVEDETAILS Save details (Ctrl+S): add the project, or write what changed.
        %   SAVED is false when something stopped the save (a refusal, or
        %   "Go back" in the confirmation); nothing was then written.
        saved = false;
        if busy
            return
        end
        busy = true;
        try
            saved = saveDetails();
        catch saveErr
            busy = false;
            uialert(f, string(saveErr.message), "Invalid input");
            return
        end
        busy = false;
    end

    function saved = saveDetails()
        saved = false;
        [args, clearCols, changes] = detailChanges();
        if strlength(pid) == 0
            if ~any(strcmp(args(1:2:end), 'Name'))
                uialert(f, "Name is required.", "Add project");
                return
            end
            try
                pid = db.addProject(args{:});
            catch addErr
                % For example a name another project has already.
                uialert(f, string(addErr.message), "Save project failed");
                return
            end
            changed = true;
            reloadAll();
            status.Text = "Added project " + string(local_value(specs, "Name")) + ...
                ". Its people and links can now be added.";
            saved = true;
            return
        end
        if isempty(args) && isempty(clearCols)
            status.Text = "No changes to save in the details.";
            saved = true;
            return
        end
        % Nothing is written until this is confirmed.
        if ~CarasLabDBApp.confirmChanges(f, "Project " + string(local_value(specs, "Name")) + ".", changes)
            return
        end
        if ~isempty(clearCols)
            args = [args, {"Clear", clearCols}];
        end
        try
            db.updateProject(pid, args{:});
        catch updErr
            uialert(f, string(updErr.message), "Save project failed");
            return
        end
        changed = true;
        reloadDetails();                % a link being typed is left alone
        status.Text = "Saved the details of project " + string(local_value(specs, "Name")) + ".";
        saved = true;
    end

    % ---- nested: people ---------------------------------------------------
    function reloadMembers(keepPerson)
        %RELOADMEMBERS Re-read the project's people; leave KEEPPERSON chosen if still offered.
        try
            M = db.getProjectMembers(ProjectId = pid);
        catch loadErr
            uialert(f, string(loadErr.message), "Load people failed");
            return
        end
        members = local_members(M, people);
        memberTbl.Data = local_memberTable(members);
        memberTbl.Selection = [];

        % Offered: everyone who is active, and whoever is on the project.
        offer = people.Active | ismember(people.Id, members.Id);
        ids = people.Id(offer);
        names = people.Name(offer);
        set(personDd, "Items", reshape(cellstr(["(choose a person)"; names]), 1, []), ...
            "ItemsData", reshape(cellstr([NONE; ids]), 1, []));
        if ismember(string(keepPerson), ids)
            personDd.Value = char(keepPerson);
        else
            personDd.Value = char(NONE);
        end
        inUse = members.Role(strlength(members.Role) > 0);
        roleDd.Items = reshape(cellstr(unique([local_usualRoles(); inUse], "stable")), 1, []);
        onPerson();
    end

    function onPerson()
        %ONPERSON Show the chosen person's role on the project, ready to change.
        k = find(members.Id == string(personDd.Value), 1);
        if isempty(k)
            roleDd.Value = '';
        else
            roleDd.Value = char(members.Role(k));
        end
    end

    function onPickMember(e)
        %ONPICKMEMBER Selecting a row of the People list chooses that person.
        if isempty(e.Indices)
            return
        end
        r = e.Indices(1, 1);
        if r < 1 || r > numel(members.Id)
            return
        end
        lastList = "people";
        if ismember(members.Id(r), string(personDd.ItemsData))
            personDd.Value = char(members.Id(r));
        end
        onPerson();
    end

    function onSetMember()
        %ONSETMEMBER Set: add the chosen person, or change their role.
        person = string(personDd.Value);
        if person == NONE
            uialert(f, "Choose a person first.", "People");
            return
        end
        who = local_personName(people, person);
        role = strtrim(string(roleDd.Value));
        k = find(members.Id == person, 1);
        if isempty(k)
            addArgs = {"ProjectId", pid, "PersonId", person};
            if strlength(role) > 0
                addArgs = [addArgs, {"Role", role}];
            end
            try
                db.addProjectMember(addArgs{:});
            catch addErr
                uialert(f, string(addErr.message), "Person not added");
                return
            end
            done = "Added " + who + local_asRole(role) + ".";
        else
            was = members.Role(k);
            if was == role
                status.Text = who + " is already on the project" + local_asRole(role) + ...
                    ": nothing was written.";
                return
            end
            newText = CarasLabDBApp.formatValue(role);
            roleArg = role;
            if strlength(role) == 0
                newText = "(cleared)";
                roleArg = string(missing);
            end
            change = struct("Label", "Role", "Old", CarasLabDBApp.formatValue(was), "New", newText);
            if ~CarasLabDBApp.confirmChanges(f, who + " on project " + ...
                    string(local_value(specs, "Name")) + ".", change)
                return
            end
            try
                db.updateProjectMember(ProjectId=pid, PersonId=person, Role=roleArg);
            catch updErr
                uialert(f, string(updErr.message), "Role not saved");
                return
            end
            done = who + " is now on the project" + local_asRole(role) + ".";
        end
        changed = true;
        lastList = "people";
        reloadMembers(person);
        status.Text = done;
    end

    function onRemoveMember()
        %ONREMOVEMEMBER Remove (or Delete): take the chosen person off the project.
        person = string(personDd.Value);
        k = find(members.Id == person, 1);
        if person == NONE || isempty(k)
            uialert(f, "Choose someone who is on the project, or select their row in the list, first.", ...
                "Remove person");
            return
        end
        who = members.Name(k);
        answer = uiconfirm(f, "Take " + who + " off project " + ...
            string(local_value(specs, "Name")) + "?" + newline + newline + ...
            "Nothing they recorded changes. The removal is kept in the database's history.", ...
            "Remove person", "Options", {'Remove', 'Cancel'}, ...
            "DefaultOption", 2, "CancelOption", 2, "Icon", "warning");
        if ~strcmp(answer, 'Remove')
            return
        end
        try
            db.removeProjectMember(ProjectId=pid, PersonId=person);
        catch rmErr
            uialert(f, string(rmErr.message), "Person not removed");
            return
        end
        changed = true;
        reloadMembers(NONE);
        status.Text = "Took " + who + " off the project.";
    end

    % ---- nested: links ----------------------------------------------------
    function reloadLinks(keepId)
        %RELOADLINKS Re-read the project's links; leave link KEEPID in the boxes if it is still there.
        try
            A = db.getProjectArtifacts(ProjectId = pid);
        catch loadErr
            uialert(f, string(loadErr.message), "Load links failed");
            return
        end
        links = local_links(A);
        linkTbl.Data = local_linkTable(links, roots);
        linkTbl.Selection = [];
        showLink(find(links.Id == string(keepId), 1));
    end

    function showLink(k)
        %SHOWLINK Put link K of the list into the boxes; empty or 0 = a new link.
        if isempty(k) || k < 1
            linkId = "";
            titleEd.Value = '';
            kindDd.Value = 'url';
            rootDd.Value = char(NONE);
            locEd.Value = '';
            linkDescEd.Value = '';
            linkHint.Text = "A new link: type its title and where it is, then Save link.";
            if strlength(pid) == 0
                linkHint.Text = "";         % nothing to add a link to yet
            end
        else
            linkId = links.Id(k);
            titleEd.Value = char(links.Title(k));
            kindDd.Value = char(links.Kind(k));
            if links.Kind(k) == "file"
                locEd.Value = char(links.Path(k));
                if ismember(links.Root(k), string(rootDd.ItemsData))
                    rootDd.Value = char(links.Root(k));
                else
                    rootDd.Value = char(NONE);
                end
            else
                locEd.Value = char(links.Uri(k));
                rootDd.Value = char(NONE);
            end
            linkDescEd.Value = char(links.Desc(k));
            linkHint.Text = "Editing """ + links.Title(k) + """. New starts another link.";
        end
        linkHint.Tooltip = linkHint.Text;
        onKind();
    end

    function onKind()
        %ONKIND A file is found by storage root and path, everything else by its link.
        isFile = string(kindDd.Value) == "file";
        rootDd.Enable = local_onOff(isFile && strlength(pid) > 0);
        if isFile
            locEd.Placeholder = "path below the storage root, e.g. protocols/iacuc-2025.pdf";
        else
            locEd.Placeholder = "https://…";
        end
    end

    function onPickLink(e)
        %ONPICKLINK Selecting a row of the Links list puts that link into the boxes.
        if isempty(e.Indices)
            return
        end
        r = e.Indices(1, 1);
        if r < 1 || r > numel(links.Id)
            return
        end
        lastList = "links";
        showLink(r);
    end

    function onNewLink()
        %ONNEWLINK New (Ctrl+N): empty the boxes for another link.
        if strlength(pid) == 0
            return
        end
        linkTbl.Selection = [];
        showLink(0);
        try
            focus(titleEd);
        catch
        end
    end

    function L = readLink()
        %READLINK The link as typed.
        L = struct();
        L.Title = strtrim(string(titleEd.Value));
        L.Kind  = string(kindDd.Value);
        L.Loc   = strtrim(string(locEd.Value));
        L.Root  = string(rootDd.Value);
        L.Desc  = strtrim(string(linkDescEd.Value));
    end

    function tf = linkDirty()
        %LINKDIRTY Whether the boxes hold a link, or changes to one, that Save link has not written.
        tf = false;
        if strlength(pid) == 0
            return
        end
        L = readLink();
        k = find(links.Id == linkId, 1);
        if isempty(k)
            tf = strlength(L.Title) > 0 || strlength(L.Loc) > 0 || strlength(L.Desc) > 0;
        else
            [a, c] = local_linkChanges(L, links, k, roots);
            tf = ~isempty(a) || ~isempty(c);
        end
    end

    function onSaveLink()
        %ONSAVELINK Save link: add the link in the boxes, or write what changed in it.
        L = readLink();
        k = find(links.Id == linkId, 1);
        if isempty(k) && L.Kind == "url"
            % A pasted Google link says what it is.
            L.Kind = local_kindOfLink(L.Loc);
        end
        % The scheme is asked of a link added, or whose location or kind is changed:
        % one stored without (the API allows it) can still have its title corrected.
        checkScheme = isempty(k) || L.Kind ~= links.Kind(k) || L.Loc ~= links.Uri(k);
        problem = local_linkProblem(L, NONE, checkScheme);
        if strlength(problem) > 0
            uialert(f, problem, "Link not saved");
            return
        end
        if isempty(k)
            addArgs = {"ProjectId", pid, "Title", L.Title, "Kind", L.Kind};
            if L.Kind == "file"
                addArgs = [addArgs, {"StorageRootId", double(L.Root), "RelativePath", L.Loc}];
            else
                addArgs = [addArgs, {"Uri", L.Loc}];
            end
            if strlength(L.Desc) > 0
                addArgs = [addArgs, {"Description", L.Desc}];
            end
            try
                db.addProjectArtifact(addArgs{:});
            catch addErr
                % For example a path that is not relative: the database's own explanation.
                uialert(f, string(addErr.message), "Link not saved");
                return
            end
            changed = true;
            lastList = "links";
            reloadLinks("");                % the boxes are empty for the next link
            status.Text = "Added the link """ + L.Title + """.";
            return
        end

        [updArgs, clearCols, changes] = local_linkChanges(L, links, k, roots);
        if isempty(updArgs) && isempty(clearCols)
            status.Text = "No changes to save in the link """ + links.Title(k) + """.";
            return
        end
        if ~CarasLabDBApp.confirmChanges(f, "Link """ + links.Title(k) + """ of project " + ...
                string(local_value(specs, "Name")) + ".", changes)
            return
        end
        if ~isempty(clearCols)
            updArgs = [updArgs, {"Clear", clearCols}];
        end
        try
            db.updateProjectArtifact(linkId, updArgs{:});
        catch updErr
            uialert(f, string(updErr.message), "Link not saved");
            return
        end
        changed = true;
        lastList = "links";
        reloadLinks(linkId);
        status.Text = "Saved the link """ + L.Title + """.";
    end

    function onRemoveLink()
        %ONREMOVELINK Remove (or Delete): take the link in the boxes off the project.
        k = find(links.Id == linkId, 1);
        if isempty(k)
            uialert(f, "Select the link in the list first.", "Remove link");
            return
        end
        title = links.Title(k);
        answer = uiconfirm(f, "Take the link """ + title + """ off project " + ...
            string(local_value(specs, "Name")) + "?" + newline + newline + ...
            "The document itself is not touched. The removal is kept in the database's history.", ...
            "Remove link", "Options", {'Remove', 'Cancel'}, ...
            "DefaultOption", 2, "CancelOption", 2, "Icon", "warning");
        if ~strcmp(answer, 'Remove')
            return
        end
        try
            db.removeProjectArtifact(linkId);
        catch rmErr
            uialert(f, string(rmErr.message), "Link not removed");
            return
        end
        changed = true;
        reloadLinks("");
        status.Text = "Took the link """ + title + """ off the project.";
    end

    function onOpenLink()
        %ONOPENLINK Open (Ctrl+O): show the link in the boxes in the web browser.
        %   Only an http or https link is handed to the browser: what is
        %   stored is text someone typed, and other schemes can run things.
        L = readLink();
        if strlength(L.Loc) == 0
            uialert(f, "Select a link in the list first.", "Open link");
            return
        end
        if L.Kind == "file"
            uialert(f, "A file on lab storage, at" + newline + newline + "    " + ...
                local_location(L.Kind, L.Loc, L.Root, roots) + newline + newline + ...
                "Open it from where that storage is mounted on this computer.", ...
                "Open link", "Icon", "info");
            return
        end
        if isempty(regexp(char(L.Loc), '^https?://\S+$', 'once'))
            uialert(f, "Only http and https links are opened from here. This one is" + ...
                newline + newline + "    " + L.Loc, "Open link", "Icon", "info");
            return
        end
        try
            web(char(L.Loc), "-browser");
            status.Text = "Opened " + L.Loc + " in the web browser.";
        catch openErr
            uialert(f, string(openErr.message), "Open link failed");
        end
    end
end

% =============================================================================
% Details
% =============================================================================
function specs = local_specs()
    %LOCAL_SPECS The details as field specs (see CarasLabDBApp.fieldChange).
    %   Key is the Name= argument of addProject / updateProject, Col the
    %   column. Value is what the database holds (the defaults of a project
    %   that does not exist yet).
    specs = [ ...
        local_spec("Name",        "name",         "Name",         "text"), ...
        local_spec("ProtocolIds", "protocol_ids", "Protocol IDs", "text"), ...
        local_spec("StartedOn",   "started_on",   "Started on",   "datetime"), ...
        local_spec("IsActive",    "is_active",    "Active",       "bool"), ...
        local_spec("Description", "description",  "Description",  "textarea"), ...
        local_spec("Notes",       "notes",        "Notes",        "textarea")];
    specs(3).Value = NaT;
    specs(4).Value = true;
end

function s = local_spec(key, col, label, type)
    s = struct("Key", string(key), "Col", string(col), "Label", string(label), ...
        "Type", string(type), "Choices", strings(1, 0), "Value", string(missing));
end

function specs = local_fill(specs, R)
    %LOCAL_FILL Set each spec's Value from the project row R (getProjects).
    vars = string(R.Properties.VariableNames);
    for i = 1:numel(specs)
        if ~ismember(specs(i).Col, vars)
            continue
        end
        col = R.(char(specs(i).Col));
        switch specs(i).Type
            case "datetime"
                specs(i).Value = local_day(col);
            case "bool"
                specs(i).Value = local_bool(col);
            otherwise
                t = local_text(col);
                specs(i).Value = t(1);
        end
    end
end

function v = local_value(specs, key)
    v = specs(find([specs.Key] == key, 1)).Value;
end

function s = local_shown(v)
    %LOCAL_SHOWN Stored text as a box shows it (NULL is an empty box).
    s = string(v);
    if isempty(s) || ismissing(s(1))
        s = "";
    else
        s = s(1);
    end
end

function d = local_day(col)
    %LOCAL_DAY A fetched date as an unzoned day for the date picker (NULL -> NaT).
    d = NaT;
    try
        if iscell(col)
            col = col{1};
        end
        if isempty(col)
            return
        end
        if isdatetime(col)
            v = col(1);
        else
            t = string(col);
            if ismissing(t(1)) || strlength(t(1)) == 0
                return
            end
            v = datetime(t(1));
        end
        if isnat(v)
            return
        end
        v.TimeZone = "";
        d = dateshift(v, "start", "day");
    catch
        d = NaT;
    end
end

function tf = local_bool(col)
    %LOCAL_BOOL A fetched boolean as a logical scalar (unreadable -> true).
    tf = true;
    try
        if iscell(col)
            col = col{1};
        end
        if isstring(col) || ischar(col)
            tf = ismember(lower(strtrim(string(col(1, :)))), ["1", "true", "t", "yes", "on"]);
        elseif ~isempty(col)
            tf = logical(col(1));
        end
    catch
        tf = true;
    end
end

% =============================================================================
% People
% =============================================================================
function r = local_usualRoles()
    r = ["PI"; "lead"; "experimenter"; "analyst"; "member"];
end

function p = local_noPeople()
    p = struct("Id", strings(0, 1), "Name", strings(0, 1), "Active", false(0, 1));
end

function p = local_people(db)
    %LOCAL_PEOPLE Every person: Id, Name and whether they are active.
    p = local_noPeople();
    P = db.getPersons();
    if height(P) == 0
        return
    end
    p.Id = local_text(P.person_id);
    p.Name = local_text(P.full_name);
    p.Name(ismissing(p.Name)) = p.Id(ismissing(p.Name));
    act = P.is_active;
    if iscell(act)
        act = cellfun(@(v) ~isempty(v) && logical(v(1)), act);
    end
    p.Active = logical(reshape(act, [], 1));
end

function name = local_personName(people, id)
    k = find(people.Id == id, 1);
    if isempty(k)
        name = "person " + id;
    else
        name = people.Name(k);
    end
end

function m = local_noMembers()
    z = strings(0, 1);
    m = struct("Id", z, "Name", z, "Role", z, "Since", z);
end

function m = local_members(M, people)
    %LOCAL_MEMBERS The project's people (getProjectMembers), by name.
    m = local_noMembers();
    if ~istable(M) || height(M) == 0
        return
    end
    m.Id = local_text(M.person_id);
    m.Name = strings(numel(m.Id), 1);
    for i = 1:numel(m.Id)
        m.Name(i) = local_personName(people, m.Id(i));
    end
    m.Role = local_blank(local_text(M.role));
    m.Since = local_when(M.added_at);
    [~, order] = sort(lower(m.Name));
    m = structfun(@(c) c(order), m, "UniformOutput", false);
end

function T = local_memberTable(m)
    cols = ["Person", "Role", "On the project since"];
    if isempty(m.Id)
        T = local_emptyTable(cols);
    else
        T = table(m.Name, m.Role, m.Since, 'VariableNames', cellstr(cols));
    end
end

function s = local_asRole(role)
    if strlength(role) == 0
        s = " with no role";
    else
        s = " as " + role;
    end
end

% =============================================================================
% Links
% =============================================================================
function k = local_kinds()
    k = ["url"; "google_doc"; "google_sheet"; "file"; "other"];
end

function k = local_kindLabels()
    k = ["Web link"; "Google Doc"; "Google Sheet"; "File on lab storage"; "Other"];
end

function label = local_kindLabel(kind)
    kinds = local_kinds();
    labels = local_kindLabels();
    k = find(kinds == kind, 1);
    if isempty(k)
        label = string(kind);
    else
        label = labels(k);
    end
end

function kind = local_kindOfLink(loc)
    %LOCAL_KINDOFLINK What a pasted link is: a Google Doc, a Google Sheet, or a web link.
    low = lower(loc);
    if contains(low, "docs.google.com/document")
        kind = "google_doc";
    elseif contains(low, "docs.google.com/spreadsheets")
        kind = "google_sheet";
    else
        kind = "url";
    end
end

function r = local_roots(db)
    %LOCAL_ROOTS The storage roots: Id as text, and Name. Empty if they cannot be read.
    r = struct("Id", strings(0, 1), "Name", strings(0, 1));
    try
        R = db.getStorageRoots();
        if height(R) > 0
            r.Id = local_text(R.root_id);
            r.Name = local_text(R.name);
        end
    catch
    end
end

function l = local_noLinks()
    z = strings(0, 1);
    l = struct("Id", z, "Title", z, "Kind", z, "Uri", z, "Root", z, "Path", z, "Desc", z);
end

function l = local_links(A)
    %LOCAL_LINKS The project's links (getProjectArtifacts) as string columns.
    %   Root is the storage root id as text ("" for a link); missing text is "".
    l = local_noLinks();
    if ~istable(A) || height(A) == 0
        return
    end
    l.Id    = local_text(A.project_artifact_id);
    l.Title = local_blank(local_text(A.title));
    l.Kind  = local_blank(local_text(A.kind));
    l.Uri   = local_blank(local_text(A.uri));
    l.Root  = local_blank(local_text(A.storage_root_id));
    l.Path  = local_blank(local_text(A.relative_path));
    l.Desc  = local_blank(local_text(A.description));
    [~, order] = sort(lower(l.Title));
    l = structfun(@(c) c(order), l, "UniformOutput", false);
end

function T = local_linkTable(l, roots)
    cols = ["Title", "Kind", "Where", "Description"];
    if isempty(l.Id)
        T = local_emptyTable(cols);
        return
    end
    n = numel(l.Id);
    kind = strings(n, 1);
    where = strings(n, 1);
    for i = 1:n
        kind(i) = local_kindLabel(l.Kind(i));
        if l.Kind(i) == "file"
            where(i) = local_location("file", l.Path(i), l.Root(i), roots);
        else
            where(i) = l.Uri(i);
        end
    end
    T = table(l.Title, kind, where, l.Desc, 'VariableNames', cellstr(cols));
end

function s = local_location(kind, loc, root, roots)
    %LOCAL_LOCATION Where a link points, as one line: the link, or "root: path".
    if kind ~= "file"
        s = loc;
        return
    end
    k = find(roots.Id == root, 1);
    if isempty(k)
        s = "storage root " + root + ": " + loc;
    else
        s = roots.Name(k) + ": " + loc;
    end
end

function problem = local_linkProblem(L, none, checkScheme)
    %LOCAL_LINKPROBLEM Why the typed link cannot be saved ("" if it can).
    %   CHECKSCHEME false leaves out the scheme test (a stored link's other edits).
    problem = "";
    if strlength(L.Title) == 0
        problem = "Type a title for the link.";
    elseif L.Kind == "file"
        if L.Root == none
            problem = "Choose the storage root the file is on.";
        elseif strlength(L.Loc) == 0
            problem = "Type the file's path below the storage root.";
        end
    elseif strlength(L.Loc) == 0
        problem = "Type or paste the link.";
    elseif checkScheme && L.Kind ~= "other" && isempty(regexp(char(L.Loc), '^[A-Za-z][A-Za-z0-9+.\-]*:\S', 'once'))
        problem = "A link starts with its scheme, for example https://. This one is" + ...
            newline + newline + "    " + L.Loc + newline + newline + ...
            "Paste the whole address, or choose the kind Other for a location that is not a link.";
    end
end

function [args, clearCols, changes] = local_linkChanges(L, links, k, roots)
    %LOCAL_LINKCHANGES What saving the typed link L over stored link K would write.
    %   ARGS are Name=Value arguments for updateProjectArtifact, CLEARCOLS
    %   its Clear= columns, CHANGES what is shown to the user. A file is
    %   located by root and path and has no link; every other kind is the
    %   reverse, so a change of kind across the two moves the location and
    %   clears the old one.
    args = {};
    clearCols = strings(1, 0);
    changes = struct("Label", {}, "Old", {}, "New", {});
    fmt = @(t) CarasLabDBApp.formatValue(t);

    if L.Title ~= links.Title(k)
        args = [args, {"Title", L.Title}];
        changes(end+1) = struct("Label", "Title", "Old", fmt(links.Title(k)), "New", fmt(L.Title));
    end
    if L.Kind ~= links.Kind(k)
        args = [args, {"Kind", L.Kind}];
        changes(end+1) = struct("Label", "Kind", "Old", fmt(local_kindLabel(links.Kind(k))), ...
            "New", fmt(local_kindLabel(L.Kind)));
    end

    wasFile = links.Kind(k) == "file";
    isFile = L.Kind == "file";
    moved = false;
    if isFile
        if ~wasFile || L.Root ~= links.Root(k)
            args = [args, {"StorageRootId", double(L.Root)}];
            moved = true;
        end
        if ~wasFile || L.Loc ~= links.Path(k)
            args = [args, {"RelativePath", L.Loc}];
            moved = true;
        end
        if ~wasFile
            clearCols(end+1) = "uri";
        end
    else
        if wasFile || L.Loc ~= links.Uri(k)
            args = [args, {"Uri", L.Loc}];
            moved = true;
        end
        if wasFile
            clearCols = [clearCols, "storage_root_id", "relative_path"];
        end
    end
    if moved
        if wasFile
            was = local_location("file", links.Path(k), links.Root(k), roots);
        else
            was = links.Uri(k);
        end
        changes(end+1) = struct("Label", "Where", "Old", fmt(was), ...
            "New", fmt(local_location(L.Kind, L.Loc, L.Root, roots)));
    end

    if L.Desc ~= links.Desc(k)
        if strlength(L.Desc) == 0
            clearCols(end+1) = "description";
            changes(end+1) = struct("Label", "Description", "Old", fmt(links.Desc(k)), "New", "(cleared)");
        else
            args = [args, {"Description", L.Desc}];
            changes(end+1) = struct("Label", "Description", "Old", fmt(links.Desc(k)), "New", fmt(L.Desc));
        end
    end
end

% =============================================================================
% Shared helpers
% =============================================================================
function T = local_emptyTable(cols)
    T = table('Size', [0 numel(cols)], ...
        'VariableTypes', repmat({'string'}, 1, numel(cols)), ...
        'VariableNames', cellstr(cols));
end

function s = local_text(col)
    %LOCAL_TEXT A fetched column as a string column vector (NULL -> missing).
    if iscell(col)
        s = strings(numel(col), 1);
        for i = 1:numel(col)
            v = col{i};
            if (isstring(v) && isscalar(v)) || ischar(v)
                s(i) = string(v);
            elseif isnumeric(v) && isscalar(v) && ~isnan(v)
                s(i) = string(v);
            else
                s(i) = string(missing);
            end
        end
    elseif isnumeric(col)
        s = reshape(string(col), [], 1);
        s(isnan(reshape(double(col), [], 1))) = string(missing);   % a column of NULLs
    else
        s = reshape(string(col), [], 1);
    end
end

function s = local_blank(s)
    %LOCAL_BLANK Missing text shown as "".
    s(ismissing(s)) = "";
end

function s = local_when(col)
    %LOCAL_WHEN Timestamps as "yyyy-MM-dd" text (the session zone is local).
    if isdatetime(col)
        col.Format = "yyyy-MM-dd";
        s = reshape(string(col), [], 1);
    else
        s = local_text(col);
    end
    s(ismissing(s)) = "";
end

function state = local_onOff(tf)
    if tf
        state = "on";
    else
        state = "off";
    end
end

function pos = local_center(w, h)
    su = get(groot, "ScreenSize");
    pos = [su(3)/2 - w/2, su(4)/2 - h/2, w, h];
end
