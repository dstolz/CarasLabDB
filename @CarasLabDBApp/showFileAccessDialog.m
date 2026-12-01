function nRecorded = showFileAccessDialog(obj, artifactId)
%SHOWFILEACCESSDIALOG Is a recorded file where CarasLabDB expects it? If not, why, and find it.
%
%   n = showFileAccessDialog(obj, artifactId)
%
%   Opened by Locate file… (Ctrl+O) for the selected row of the Artifacts
%   tab. It says, in plain language, whether the file can be reached on this
%   computer at its recorded location, and shows what the file is: its name,
%   animal, session, experiment and original recorded location (the
%   artifact id, checksum and other technical details only on request).
%
%   The judgment is CARASLABDBAPP.FILEACCESS: a file is reported missing only
%   when its storage location is reachable and the folder it would be in can
%   be listed. A NAS that is not connected, a share that looks empty, a
%   folder or file this account may not read, and a folder that is another
%   storage location are each said as such, and the file is NOT reported
%   missing. Nothing is written by this window itself.
%
%   Where the storage location is on this computer comes from this
%   computer's CarasLabDB client settings (labclient.Settings); it can be
%   typed or browsed to here, for this window only, and Check again
%   (Ctrl+R) looks again. A file whose move was recorded is followed to
%   its recorded new location (the window says so); a file recorded as
%   deleted or replaced is said to be, and not looked for.
%
%   When the file is missing, or a different file is at its location, Find
%   this file (Ctrl+F) opens the search (CARASLABDBAPP/SHOWFINDFILEDIALOG)
%   with the storage location filled in, starting in the deepest folder of
%   the file's path that is still there; it widens from there one folder at
%   a time. What it records is checked here again afterwards.
%
%   Returns the number of files whose location was recorded. Esc or Close
%   ends the window.
%
%   See also CARASLABDBAPP.FILEACCESS, CARASLABDBAPP/SHOWFINDFILEDIALOG,
%   CARASLABDBAPP/SHOWFILEDISPOSITIONDIALOG, LABCLIENT.ROOTS.

    arguments
        obj (1,1) CarasLabDBApp
        artifactId (1,1) string
    end

    db = obj.Db;
    nRecorded = 0;
    GREY = [0.35 0.35 0.35];
    info = struct();                    % what the database says (local_resolve)
    acc = struct("State", "", "CanSearch", false, "Folder", "", "LocalPath", "");
    roots = db.getStorageRoots();
    rootIds = reshape(double(roots.root_id), [], 1);
    rootNames = local_text(roots.name);
    mountTyped = false;                 % the person typed or chose the mount here

    f = uifigure("Name", "File location", "Position", local_center(820, 520), ...
        "WindowStyle", "modal", "KeyPressFcn", @(~,e) onKey(e));
    g = uigridlayout(f, [6 1]);
    g.RowHeight = {28, 54, 150, 28, '1x', 30};
    g.ColumnWidth = {'1x'};
    g.Padding = [14 14 14 14];
    g.RowSpacing = 8;

    titleLbl = uilabel(g, "Tag", "title", "FontWeight", "bold", "FontSize", 16, ...
        "Text", "Checking the file…");
    msgLbl = uilabel(g, "Tag", "message", "WordWrap", "on", "Text", "", ...
        "VerticalAlignment", "top");

    ident = uigridlayout(g, [6 2]);
    ident.ColumnWidth = {170, '1x'};
    ident.RowHeight = repmat({20}, 1, 6);
    ident.Padding = [0 0 0 0];
    ident.RowSpacing = 4;
    labels = ["File", "Animal", "Session", "Experiment", "Original location", "On this computer"];
    tags = ["file", "animal", "session", "experiment", "expected", "local"];
    vals = gobjects(1, numel(labels));
    for k = 1:numel(labels)
        uilabel(ident, "Text", labels(k) + ":", "FontColor", GREY);
        vals(k) = uilabel(ident, "Tag", tags(k), "Text", "", "Interpreter", "none");
    end

    mountRow = uigridlayout(g, [1 4]);
    mountRow.ColumnWidth = {170, '1x', 90, 110};
    mountRow.Padding = [0 0 0 0];
    mountLbl = uilabel(mountRow, "Text", "Storage location is at");
    mountEf = uieditfield(mountRow, "text", "Tag", "mount", ...
        "Placeholder", "where the storage location is on this computer, e.g. Z:\", ...
        "Tooltip", "Where this file's storage location is on this computer (for this window only)", ...
        "ValueChangedFcn", @(~,~) onMountTyped());
    uibutton(mountRow, "Text", "Browse…", "Tooltip", "Choose the folder of the storage location", ...
        "ButtonPushedFcn", @(~,~) onBrowse());
    uibutton(mountRow, "Text", "Check again", "Tag", "check", ...
        "Tooltip", "Look for the file at its location again (Ctrl+R)", ...
        "ButtonPushedFcn", @(~,~) recheck());

    details = uitextarea(g, "Tag", "detailsText", "Editable", "off", "Visible", "off", ...
        "Value", {''}, "Tooltip", "Technical details; the text can be selected and copied");

    foot = uigridlayout(g, [1 5]);
    foot.ColumnWidth = {'1x', 190, 80, 90, 150};
    foot.Padding = [0 0 0 0];
    uilabel(foot, "FontColor", GREY, "Text", "Nothing is changed by this window.");
    uicheckbox(foot, "Text", "Show technical details", "Tag", "details", ...
        "ValueChangedFcn", @(src,~) set(details, "Visible", matlab.lang.OnOffSwitchState(src.Value)));
    uibutton(foot, "Text", "Help", "Tooltip", "Keyboard shortcuts (Ctrl+?)", ...
        "ButtonPushedFcn", @(~,~) CarasLabDBApp.showShortcutHelp(f, "fileaccess"));
    uibutton(foot, "Text", "Close", "Tooltip", "Close (Esc)", ...
        "ButtonPushedFcn", @(~,~) uiresume(f));
    findBtn = uibutton(foot, "Text", "Find this file", "Tag", "find", "FontWeight", "bold", ...
        "Enable", "off", "Tooltip", "Look for the file by its contents (Ctrl+F)", ...
        "ButtonPushedFcn", @(~,~) onFind());

    try
        reload();
    catch loadErr
        delete(f);
        rethrow(loadErr);
    end
    uiwait(f);
    if isvalid(f), delete(f); end
    return

    % ---- nested callbacks -------------------------------------------------
    function onKey(e)
        %ONKEY Ctrl+F finds, Ctrl+R checks again, Esc closes, Ctrl+? lists the shortcuts.
        mods = string(e.Modifier);
        ctrl = any(mods == "control") || any(mods == "command");
        key  = string(e.Key);
        if ctrl && (ismember(key, ["slash", "questionmark", "help"]) || ...
                string(e.Character) == "?")
            CarasLabDBApp.showShortcutHelp(f, "fileaccess");
        elseif key == "escape"
            uiresume(f);
        elseif key == "f" && ctrl
            onFind();
        elseif key == "r" && ctrl
            recheck();
        end
    end

    function reload()
        %RELOAD Read what the database says of the file, then look for it.
        info = local_resolve(db, artifactId, rootIds, rootNames);
        vals(1).Text = info.Name;
        vals(2).Text = local_or(info.SubjectId, "(not recorded)");
        vals(3).Text = local_or(info.Session, "(none)");
        vals(4).Text = local_or(info.Experiment, "(not known)");
        vals(5).Text = info.OriginalPlace;
        mountLbl.Text = local_or(info.RootName, "Storage location") + " is at";
        if ~mountTyped
            mountEf.Value = char(local_mappedPath(info.RootName));
        end
        recheck();
    end

    function onMountTyped()
        mountTyped = true;
        recheck();
    end

    function recheck()
        %RECHECK Look for the file at its recorded location (Ctrl+R).
        if strlength(info.Blocked) > 0
            acc = struct("State", "recorded", "CanSearch", false, "Folder", "", "LocalPath", "");
            show(info.BlockedTitle, info.Blocked, [0.55 0.30 0.00]);
            return
        end
        titleLbl.Text = "Checking the file…";
        drawnow limitrate;
        acc = CarasLabDBApp.fileAccess(string(mountEf.Value), info.Rel, ...
            ExpectedBytes=info.Size, RootName=info.RootName);
        switch acc.State
            case "present"
                colour = [0.10 0.45 0.10];
            case {"missing", "changed", "not_a_file"}
                colour = [0.70 0.10 0.10];
            otherwise
                colour = [0.55 0.30 0.00];
        end
        message = acc.Message;
        if strlength(info.MovedNote) > 0
            message = info.MovedNote + " " + message;
        end
        if acc.CanSearch && ~info.Searchable
            message = message + " " + info.NotSearchable;
        end
        show(acc.Title, message, colour);
    end

    function show(titleText, message, colour)
        titleLbl.Text = titleText;
        titleLbl.FontColor = colour;
        msgLbl.Text = message;
        msgLbl.Tooltip = message;
        vals(6).Text = local_or(acc.LocalPath, "(not known)");
        findBtn.Enable = matlab.lang.OnOffSwitchState(acc.CanSearch && info.Searchable);
        details.Value = cellstr(local_details(info, acc, string(mountEf.Value)));
    end

    function onBrowse()
        start = string(mountEf.Value);
        if strlength(start) == 0 || ~isfolder(start)
            start = string(pwd);
        end
        chosen = uigetdir(char(start), "Choose the folder of the storage location");
        figure(f);
        if ~isequal(chosen, 0)
            mountEf.Value = chosen;
            onMountTyped();
        end
    end

    function onFind()
        %ONFIND Find this file (Ctrl+F): the search, started where the file was.
        if ~acc.CanSearch || ~info.Searchable
            return
        end
        mount = string(mountEf.Value);
        start = string(acc.Folder);
        if strlength(start) > 0 && local_samePath(start, mount)
            start = "";             % the whole storage location
        end
        n = obj.showFindFileDialog(info.CurrentId, "", MountPath=mount, SearchFolder=start);
        nRecorded = nRecorded + n;
        if ~isvalid(f)
            return
        end
        if n > 0
            reload();
        end
        figure(f);
    end
end

% =============================================================================
function info = local_resolve(db, id, rootIds, rootNames)
    %LOCAL_RESOLVE What the database says of artifact ID's file, following recorded moves.
    info = struct("Id", id, "CurrentId", id, "Name", "", "SubjectId", "", "Session", "", ...
        "Experiment", "", "RootId", NaN, "RootName", "", "Rel", "", "Size", [], ...
        "Checksum", "", "Algo", "", "OriginalPlace", "", "MovedNote", "", ...
        "Blocked", "", "BlockedTitle", "", "Searchable", true, "NotSearchable", "", ...
        "LastCheck", "");
    A = db.getArtifacts(ArtifactId=id, ActiveOnly=false);
    if height(A) == 0
        error("CarasLabDBApp:notFound", "No artifact %s.", id);
    end
    info = local_fill(info, A, db, rootIds, rootNames);
    info.OriginalPlace = local_place(info.RootId, info.Rel, rootIds, rootNames);
    if ~local_isCurrent(A)
        info.Blocked = "This is an earlier or withdrawn record of the file (it was corrected " + ...
            "or retracted), so its location is not looked at. Tick ""Active only"" in the " + ...
            "main window and select the current record.";
        info.BlockedTitle = "This record is not the current one.";
        return
    end

    cur = id;
    for hop = 1:50
        P = db.getArtifacts(ArtifactId=cur, ActiveOnly=true, PresentOnly=true);
        if height(P) > 0
            break
        end
        D = db.getArtifactDispositions(ArtifactId=cur, LatestPerFile=true);
        if height(D) == 0
            break
        end
        what = local_text(D.disposition(1));
        when = local_when(local_time(D.occurred_at(1)));
        next = local_text(D.successor_artifact_id(1));
        if what == "moved" && strlength(next) > 0
            N = db.getArtifacts(ArtifactId=next, ActiveOnly=false);
            if height(N) == 0
                break
            end
            info = local_fill(info, N, db, rootIds, rootNames);
            info.CurrentId = next;
            info.MovedNote = "Its move was recorded (no later than " + when + "): it is " + ...
                "now expected at " + local_place(info.RootId, info.Rel, rootIds, rootNames) + ".";
            cur = next;
            continue
        end
        if what == "deleted"
            info.BlockedTitle = "This file is recorded as deleted.";
            info.Blocked = "CarasLabDB records that this file was deleted (" + when + "), so " + ...
                "it is not expected to exist and is not looked for. If it has come back, " + ...
                "record it as restored with File… (Ctrl+Shift+F).";
        elseif what == "replaced"
            info.BlockedTitle = "This file is recorded as replaced by a newer version.";
            info.Blocked = "CarasLabDB records that this file was replaced (" + when + "). " + ...
                "The newer version is a record of its own. If this one has come back, record " + ...
                "it as restored with File… (Ctrl+Shift+F).";
        end
        break
    end
    if ~ismember(info.Algo, ["sha256", "md5"])
        info.Searchable = false;
        info.NotSearchable = "It cannot be looked for here: its checksum (" + info.Algo + ...
            ") cannot be computed by this program.";
    end
    try
        V = db.getArtifactVerifications(ArtifactId=info.CurrentId, ByFile=true);
        if height(V) > 0
            info.LastCheck = local_text(V.status(1)) + ", " + ...
                local_when(local_time(V.verified_at(1)));
        end
    catch
    end
end

function info = local_fill(info, A, db, rootIds, rootNames)
    %LOCAL_FILL The file's columns from artifact row A, and who and what it is about.
    info.RootId = double(A.storage_root_id(1));
    name = rootNames(rootIds == info.RootId);
    if ~isempty(name)
        info.RootName = name(1);
    end
    info.Rel = local_text(A.relative_path(1));
    parts = split(info.Rel, "/");
    info.Name = parts(end);
    n = A.size_bytes(1);
    if iscell(n), n = n{1}; end
    if isempty(n) || (isnumeric(n) && isnan(n))
        info.Size = [];
    else
        info.Size = double(n);
    end
    info.Checksum = local_text(A.checksum(1));
    info.Algo = local_text(A.checksum_algo(1));
    info.SubjectId = local_text(A.subject_id(1));
    try
        sid = local_text(A.session_id(1));
        if strlength(sid) > 0
            S = db.getSessions(SessionId=sid);
            if height(S) > 0
                info.Session = local_text(S.label(1));
            end
        end
        eid = local_text(A.produced_by_event_id(1));
        if strlength(eid) > 0
            E = db.getEvents(EventId=eid, ActiveOnly=false);
            if height(E) > 0
                info.Experiment = local_text(E.event_type(1));
                when = local_time(E.occurred_at(1));
                if ~isnat(when(1))
                    info.Experiment = info.Experiment + ", " + local_when(when(1));
                end
            end
        end
    catch
        % Shown as a help only; a failed lookup leaves it out.
    end
end

function tf = local_isCurrent(A)
    %LOCAL_ISCURRENT Whether the row read from artifact_version is current (not superseded or retracted).
    tf = true;
    if ismember("is_current", A.Properties.VariableNames)
        v = A.is_current(1);
        if iscell(v), v = v{1}; end
        if islogical(v) || isnumeric(v)
            tf = logical(v);
        else
            tf = any(string(v) == ["t", "true", "1"]);
        end
    end
end

function lines = local_details(info, acc, mount)
    %LOCAL_DETAILS The technical details, one fact per line.
    lines = [ ...
        "Artifact (selected): " + info.Id
        "Artifact (current location): " + info.CurrentId
        "Storage root: " + info.RootName + " (" + string(info.RootId) + ")"
        "Relative path: " + info.Rel
        "Checksum: " + info.Algo + " " + info.Checksum
        "Size: " + local_sizeText(info.Size)
        "Storage root on this computer: " + local_or(mount, "(not set)")
        "Local path: " + local_or(string(acc.LocalPath), "(not known)")
        "Access state: " + string(acc.State)
        "Latest check of the file: " + local_or(info.LastCheck, "(none)")];
end

function s = local_sizeText(n)
    if isempty(n)
        s = "(not recorded)";
    else
        s = string(sprintf("%d", n)) + " bytes";
    end
end

function tf = local_samePath(a, b)
    %LOCAL_SAMEPATH Whether two folder names are the same folder as written (separators aside).
    norm = @(p) strip(replace(string(p), "\", "/"), "right", "/");
    if ispc
        tf = strcmpi(norm(a), norm(b));
    else
        tf = norm(a) == norm(b);
    end
end

function s = local_place(rootId, rel, rootIds, rootNames)
    %LOCAL_PLACE A file's place as "root:relative/path".
    name = rootNames(rootIds == rootId);
    if isempty(name)
        name = "root " + string(rootId);
    else
        name = name(1);
    end
    s = name + ":" + rel;
end

function p = local_mappedPath(rootName)
    %LOCAL_MAPPEDPATH Where this computer's client settings say ROOTNAME is ("" if not mapped).
    p = "";
    if strlength(rootName) == 0
        return
    end
    try
        s = labclient.Settings.load();
        p = string(labclient.Roots.resolve(rootName, "", s));
    catch
        p = "";
    end
    if ismissing(p)
        p = "";
    end
end

function s = local_or(s, fallback)
    %LOCAL_OR S, or FALLBACK when S is "".
    s = string(s);
    if isempty(s) || ismissing(s) || strlength(s) == 0
        s = string(fallback);
    end
end

function s = local_when(t)
    %LOCAL_WHEN A datetime as "yyyy-MM-dd HH:mm" (local), "" for NaT.
    if isempty(t) || isnat(t)
        s = "";
        return
    end
    if isempty(t.TimeZone)
        t.TimeZone = "local";
    end
    t.TimeZone = "local";
    s = string(t, "yyyy-MM-dd HH:mm");
end

function s = local_text(col)
    %LOCAL_TEXT A fetched text value or column as a string column ("" for NULL).
    if iscell(col)
        s = strings(numel(col), 1);
        for i = 1:numel(col)
            v = col{i};
            if (isstring(v) && isscalar(v)) || ischar(v)
                s(i) = string(v);
            end
        end
    else
        s = reshape(string(col), [], 1);
    end
    s(ismissing(s)) = "";
end

function t = local_time(col)
    %LOCAL_TIME A fetched timestamp column as local datetimes (the session zone is local).
    if isdatetime(col)
        t = reshape(col, [], 1);
    else
        s = local_text(col);
        t = NaT(numel(s), 1);
        for i = 1:numel(s)
            if strlength(s(i)) > 0
                try
                    t(i) = datetime(s(i));
                catch
                end
            end
        end
    end
    if isempty(t.TimeZone)
        t.TimeZone = "local";
    end
    % The driver may hand a timestamptz back zoned (UTC): the same instant,
    % read on this computer's clock, so a date and a time taken from it are local.
    t.TimeZone = "local";
end

function pos = local_center(w, h)
    su = get(groot, "ScreenSize");
    pos = [su(3)/2 - w/2, su(4)/2 - h/2, w, h];
end
