function nRecorded = showFindFileDialog(obj, artifactIds, findings, opts)
%SHOWFINDFILEDIALOG Find missing files by their contents and, once confirmed, record where they are.
%
%   n = showFindFileDialog(obj, artifactIds)
%   n = showFindFileDialog(obj, artifactIds, findings)
%   n = showFindFileDialog(obj, artifactIds, findings, MountPath=p, SearchFolder=d)
%
%   Opened by "Find this file" in the file-location window
%   (CARASLABDBAPP/SHOWFILEACCESSDIALOG, Ctrl+O on the Artifacts tab) and by
%   Find files… (Ctrl+F) in the integrity report. ARTIFACTIDS are artifact
%   rows; FINDINGS, when given, is the integrity finding about each (shown
%   until a search is run). MountPath= (where the file's storage root is on
%   this computer) and SearchFolder= (a folder below it to look in first) fill
%   in the search fields; without them the mount comes from this computer's
%   CarasLabDB client settings (labclient.Settings) and the whole storage root
%   is searched.
%
%   What a person sees is in plain language: each missing file by its name,
%   animal and original location, and for each result one of
%       Verified match     its SHA-256 (or md5) checksum is the recorded one
%       Multiple matches   more than one verified copy: a person chooses one
%       Possible match     its size (and name) fit, but its contents could
%                          not be read to the end (no permission, the file
%                          changed while it was read, or the search was
%                          stopped): it cannot be used
%       Different file     the recording's name, other contents
%       No match           the whole folder was searched
%       Search incomplete  not found, but part of the folder was not searched
%                          (a folder that could not be opened, a search that
%                          was stopped, the storage location gone during the
%                          search): never reported as "No match"
%   (CARASLABDBAPP.RECOVERYVERDICT is the rule.) A file's name or size alone
%   never makes a match. "Show technical details" adds the artifact ids and
%   the full explanation of each row.
%
%   Where to look: a storage location (storage root), the folder it is at on
%   this computer and, optionally, a folder below it (Look in the folder
%   above, Ctrl+Up, widens it one level at a time). A folder that is not
%   reachable, looks empty (an unmounted share) or holds the storage-root
%   marker of another root (.caraslabdb-root.json) is refused before
%   anything is read (CARASLABDBAPP.FILEACCESS).
%
%   Name pattern (optional): a regular expression (MATLAB regexp syntax) that
%   a file's name -- the name only, not its folder -- must match to be
%   considered at all; "Ignore case" (on by default) matches regardless of
%   letter case. It matches anywhere in the name unless anchored: ^raw\.dat$
%   is exactly raw.dat, \.dat$ any .dat file. An invalid expression is
%   refused before anything is read: one regexp rejects, and also one with
%   a group or character class left open, which regexp itself may accept
%   without an error (write \( \) \[ for those characters in a name).
%
%   Search (Ctrl+F) lists the files below the folder, one folder at a time,
%   and reads only the candidates, each once, computing their checksum with
%   the missing file's algorithm (sha256 or md5; CarasLabDB.fileChecksum).
%   The candidates for a missing file are the files of its recorded size
%   (that also match the name pattern, when one is given); for a missing
%   file with no recorded size, every file that matches the name pattern --
%   so such a file is looked for only when a pattern is given. A blake3
%   checksum cannot be computed here. Nothing is written by a search, and
%   files are only read.
%
%   Progress: a progress window is shown while the database records of the
%   files are read, while the folders are listed (folders and files so far,
%   the folder being listed, time taken; the total is not known in advance,
%   so this bar does not fill) and while the candidates are read (a bar of
%   the bytes read, the file being read, time taken and left, files found so
%   far). Stop ends the search between two folders or two chunks of a file:
%   after listing was stopped nothing is read; after reading was stopped the
%   files verified so far are listed and the rest says the search is
%   incomplete. The status line sums up what was listed, read and found.
%
%   Using a result. Select a verified match and Update location… (Ctrl+S).
%   First the file is looked at again: if it is gone, or its size or
%   modification time is not what they were when it was read, nothing is
%   written and the row says to search again. Then a confirmation shows the
%   original and the new location, the animal and session, and says that
%   only the database's record changes, never the file; with several
%   identical copies it says so and asks which. Nothing is written until it
%   is accepted:
%     * found at another path: CarasLabDB.recordArtifactMove -- the row of
%       the file at its new path (its row there if one is registered, else
%       a new row with the same event, checksum, size, role, format,
%       subject, session and attributes), the 'ok' check just made of it,
%       and a 'moved' disposition of the old file, in one transaction. The
%       old row stays, with its path: the original location is kept in the
%       file's history;
%     * found at its own path (it came back): one 'ok' check of the file
%       (CarasLabDB.addArtifactVerification), which ends the finding.
%   "When it moved" starts at the first check that did not find the file at
%   its old path (it moved no later than that); the note starts with what is
%   known. Both can be changed before recording. After the write, a summary
%   gives both locations, the match, that the file was not modified, and
%   the history row the database stored (when and under which login).
%
%   Returns the number of files recorded. Esc or Close ends the dialog.
%
%   See also CARASLABDBAPP/SHOWFILEACCESSDIALOG, CARASLABDBAPP/SHOWINTEGRITYREPORT,
%   CARASLABDB/RECORDARTIFACTMOVE, CARASLABDBAPP/SHOWFILEDISPOSITIONDIALOG,
%   CARASLABDBAPP.RECOVERYVERDICT, CARASLABDBAPP.FILEACCESS, CARASLABDB.FILECHECKSUM.

    arguments
        obj (1,1) CarasLabDBApp
        artifactIds (:,1) string
        findings (:,1) string = repmat("", numel(artifactIds), 1)
        opts.MountPath (1,1) string = ""
        opts.SearchFolder (1,1) string = ""
    end

    db = obj.Db;
    nRecorded = 0;
    busy = false;
    searchedIn = "";
    ids = unique(artifactIds, "stable");

    roots = db.getStorageRoots();
    rootIds = reshape(double(roots.root_id), [], 1);
    rootNames = local_text(roots.name);
    targets = local_noTargets();
    rows = local_emptyRows();
    GREY = [0.35 0.35 0.35];

    % ---- window -------------------------------------------------------------
    f = uifigure("Name", "Find missing files", ...
        "Position", local_center(1180, 680), "WindowStyle", "modal", ...
        "KeyPressFcn", @(~,e) onKey(e));
    g = uigridlayout(f, [8 1]);
    g.RowHeight = {22, 20, 90, 40, '1x', 26, 26, 30};
    g.ColumnWidth = {'1x'};
    g.Padding = [12 12 12 12];
    g.RowSpacing = 6;

    headLbl = uilabel(g, "FontWeight", "bold", "FontSize", 14, "Text", ...
        "Reading what CarasLabDB knows about " + string(numel(ids)) + " file(s)…");
    uilabel(g, "FontColor", GREY, "Text", ...
        "Files are recognised by their contents, so a renamed file is found too. " + ...
        "Searching only reads files; nothing changes until you confirm.");

    where = uigridlayout(g, [3 6]);
    where.ColumnWidth = {150, 170, 130, '1x', 90, 150};
    where.RowHeight = {26, 26, 26};
    where.Padding = [0 0 0 0];
    where.RowSpacing = 6;
    local_at(uilabel(where, "Text", "Storage location"), 1, 1);
    if isempty(rootIds)
        rootDd = uidropdown(where, "Items", {'(no storage roots)'}, "Enable", "off");
    else
        rootDd = uidropdown(where, "Items", cellstr(rootNames + " (" + string(rootIds) + ")"), ...
            "ItemsData", num2cell(rootIds), "Value", rootIds(1), ...
            "Tooltip", "The storage location (storage root) the files are looked for in", ...
            "ValueChangedFcn", @(~,~) onRootChanged());
    end
    local_at(rootDd, 1, 2);
    local_at(uilabel(where, "Text", "On this computer at", "HorizontalAlignment", "right"), 1, 3);
    mountEf = uieditfield(where, "text", "Tag", "mount", ...
        "Placeholder", "the folder this storage location is on this computer", ...
        "Tooltip", "Where this storage location is on this computer, e.g. Z:\ or /mnt/nas-main");
    local_at(mountEf, 1, 4);
    local_at(uibutton(where, "Text", "Browse…", "Tooltip", "Choose the folder of the storage location", ...
        "ButtonPushedFcn", @(~,~) onBrowse(mountEf)), 1, 5);
    local_at(uibutton(where, "Text", "Search", "Tag", "search", "FontWeight", "bold", ...
        "Tooltip", "Look for the files (Ctrl+F)", ...
        "ButtonPushedFcn", @(~,~) onSearch()), 1, 6);
    local_at(uilabel(where, "Text", "Look in"), 2, 1);
    folderEf = uieditfield(where, "text", "Tag", "folder", ...
        "Placeholder", "the whole storage location, or a folder below it", ...
        "Tooltip", "Only files below this folder are looked at; empty: the whole storage location");
    local_at(folderEf, 2, [2 4]);
    local_at(uibutton(where, "Text", "Browse…", "Tooltip", "Choose a folder below the storage location", ...
        "ButtonPushedFcn", @(~,~) onBrowse(folderEf)), 2, 5);
    local_at(uibutton(where, "Text", "Look in folder above", "Tag", "up", ...
        "Tooltip", "Widen the search by one folder level (Ctrl+Up)", ...
        "ButtonPushedFcn", @(~,~) onUp()), 2, 6);
    local_at(uilabel(where, "Text", "Name pattern (optional)"), 3, 1);
    patternEf = uieditfield(where, "text", "Tag", "pattern", "Placeholder", ...
        "a regular expression the file's name must match, e.g. ^G-0421_.*\.dat$", ...
        "Tooltip", "Only files whose name (not folder) matches are considered. With a pattern, a " + ...
        "missing file with no recorded size is looked for too: every file whose name matches is read.");
    local_at(patternEf, 3, [2 4]);
    ignoreCb = uicheckbox(where, "Text", "Ignore case", "Value", true, ...
        "Tooltip", "Match the name pattern regardless of upper and lower case");
    local_at(ignoreCb, 3, [5 6]);

    statusLbl = uilabel(g, "Tag", "status", "FontColor", GREY, "WordWrap", "on", "Text", "");

    tbl = uitable(g, "Tag", "results", "RowName", {}, "ColumnSortable", false, ...
        "SelectionType", "row", "Multiselect", "off", ...
        "CellSelectionCallback", @(~,~) onPick());

    whenRow = uigridlayout(g, [1 4]);
    whenRow.ColumnWidth = {150, 130, 70, '1x'};
    whenRow.Padding = [0 0 0 0];
    uilabel(whenRow, "Text", "Moved no later than");
    now0 = datetime("now", "TimeZone", "local");
    datePk = uidatepicker(whenRow, "Value", dateshift(now0, "start", "day"), ...
        "DisplayFormat", "yyyy-MM-dd", "Tooltip", "The day the file moved");
    timeEf = uieditfield(whenRow, "text", "Tag", "time", "Value", char(string(now0, "HH:mm")), ...
        "Tooltip", "The time it moved, HH:mm (24-hour)");
    whenHint = uilabel(whenRow, "FontColor", GREY, "Text", ...
        "Select a verified match: this starts when the file was first not found at its old place.");

    noteRow = uigridlayout(g, [1 2]);
    noteRow.ColumnWidth = {150, '1x'};
    noteRow.Padding = [0 0 0 0];
    uilabel(noteRow, "Text", "Note (optional)");
    noteEf = uieditfield(noteRow, "text", "Tag", "note", "Placeholder", "kept with the file's history", ...
        "Tooltip", "Stored with the record of the move");

    foot = uigridlayout(g, [1 5]);
    foot.ColumnWidth = {'1x', 190, 80, 90, 150};
    foot.Padding = [0 0 0 0];
    uilabel(foot, "FontColor", GREY, "Text", ...
        "Green rows are verified matches. Nothing is changed until you confirm.");
    detailsCb = uicheckbox(foot, "Text", "Show technical details", "Tag", "details", ...
        "Value", false, "Tooltip", "Add the artifact ids and the full explanation of each row", ...
        "ValueChangedFcn", @(~,~) showRows());
    uibutton(foot, "Text", "Help", "Tooltip", "Keyboard shortcuts (Ctrl+?)", ...
        "ButtonPushedFcn", @(~,~) CarasLabDBApp.showShortcutHelp(f, "findfile"));
    uibutton(foot, "Text", "Close", "Tooltip", "Close (Esc)", ...
        "ButtonPushedFcn", @(~,~) uiresume(f));
    uibutton(foot, "Text", "Update location…", "Tag", "record", "FontWeight", "bold", ...
        "Tooltip", "Record where the selected verified match is (Ctrl+S); asks first", ...
        "ButtonPushedFcn", @(~,~) onRecord());

    % ---- what to look for: the database's record of each file ---------------
    try
        loadTargets();
    catch loadErr
        delete(f);
        rethrow(loadErr);
    end

    uiwait(f);
    if isvalid(f), delete(f); end
    if nRecorded > 0
        obj.pStatus("Updated the recorded location of " + string(nRecorded) + " file(s)");
        obj.refreshActiveTab();
    end
    return

    % ---- nested callbacks -------------------------------------------------
    function loadTargets()
        %LOADTARGETS Read each file's row and check history, with a progress bar.
        n = numel(ids);
        dlg = uiprogressdlg(f, "Title", "Find missing files: reading the database", ...
            "Message", "Reading what CarasLabDB knows about " + string(n) + " file(s)…", ...
            "Value", 0, "ShowPercentage", "on");
        cleanup = onCleanup(@() local_close(dlg)); %#ok<NASGU>
        t0 = tic;
        last = -Inf;
        for k = 1:n
            targets(end+1) = local_target(db, ids(k), artifactIds, findings, ...
                rootIds, rootNames); %#ok<AGROW>
            if toc(t0) - last >= 0.2 || k == n
                last = toc(t0);
                dlg.Value = k / n;
                dlg.Message = "Reading what CarasLabDB knows about file " + string(k) + ...
                    " of " + string(n) + " · " + local_duration(toc(t0));
            end
        end
        headLbl.Text = local_heading(targets);
        if ~isempty(rootIds)
            rootDd.Value = local_firstRoot(targets, rootIds);
        end
        onRootChanged();
        if strlength(strtrim(opts.MountPath)) > 0
            mountEf.Value = char(opts.MountPath);
        end
        if strlength(strtrim(opts.SearchFolder)) > 0
            folderEf.Value = char(opts.SearchFolder);
        end
        rows = local_initialRows(targets);
        showRows();
        setStatusIdle();
    end

    function setStatusIdle()
        %SETSTATUSIDLE What to do first, before any search.
        here = strtrim(string(folderEf.Value));
        if strlength(here) == 0
            here = strtrim(string(mountEf.Value));
        end
        if strlength(here) == 0
            statusLbl.Text = "Say where the storage location is on this computer " + ...
                "(""On this computer at""), then press Search (Ctrl+F).";
        else
            statusLbl.Text = "Press Search (Ctrl+F) to look in " + here + ...
                ". Only files of the right size (and name pattern, when given) are read.";
        end
    end

    function onKey(e)
        %ONKEY Ctrl+F searches, Ctrl+S records, Ctrl+Up widens, Esc closes, Ctrl+? lists the shortcuts.
        mods = string(e.Modifier);
        ctrl = any(mods == "control") || any(mods == "command");
        key  = string(e.Key);
        if ctrl && (ismember(key, ["slash", "questionmark", "help"]) || ...
                string(e.Character) == "?")
            CarasLabDBApp.showShortcutHelp(f, "findfile");
        elseif key == "escape"
            if ~busy
                uiresume(f);
            end
        elseif key == "f" && ctrl
            onSearch();
        elseif key == "s" && ctrl
            onRecord();
        elseif key == "uparrow" && ctrl
            onUp();
        end
    end

    function onRootChanged()
        %ONROOTCHANGED Fill "On this computer at" from this computer's mapping of the root.
        if isempty(rootIds)
            return
        end
        name = rootNames(rootIds == rootDd.Value);
        mountEf.Value = char(local_mappedPath(name(1)));
    end

    function onBrowse(field)
        %ONBROWSE Choose a folder for FIELD, starting from what it holds.
        start = string(field.Value);
        if strlength(start) == 0 || ~isfolder(start)
            start = string(mountEf.Value);
        end
        if strlength(start) == 0 || ~isfolder(start)
            start = string(pwd);
        end
        chosen = uigetdir(char(start), "Choose a folder");
        figure(f);
        if ~isequal(chosen, 0)
            field.Value = chosen;
        end
    end

    function onUp()
        %ONUP Look in the folder above (Ctrl+Up): widen the search by one level.
        if busy
            return
        end
        mount = local_folder(mountEf.Value);
        here = strtrim(string(folderEf.Value));
        if ismissing(mount) || strlength(here) == 0
            uialert(f, "The search already covers the whole storage location.", ...
                "Look in folder above", "Icon", "info");
            return
        end
        here = local_folder(here);
        if ismissing(here) || local_prefix(here) == local_prefix(mount) || ...
                ~startsWith(local_prefix(here), local_prefix(mount), "IgnoreCase", ispc)
            folderEf.Value = '';
        else
            up = string(fileparts(char(here)));
            if local_prefix(up) == local_prefix(mount)
                folderEf.Value = '';
            else
                folderEf.Value = char(up);
            end
        end
        setStatusIdle();
    end

    function showRows()
        %SHOWROWS Put ROWS in the table.
        tbl.Data = local_table(rows, targets, rootIds, rootNames, detailsCb.Value);
        tbl.Selection = [];
        try
            removeStyle(tbl);
            found = find(ismember([rows.Kind], ["hit", "inplace"]) & ~[rows.Done]);
            warn = find(ismember([rows.Kind], ["possible", "gone", "incomplete", "stale"]) & ~[rows.Done]);
            done = find([rows.Done]);
            if ~isempty(found)
                addStyle(tbl, uistyle("BackgroundColor", [0.85 0.95 0.85]), "row", found);
            end
            if ~isempty(warn)
                addStyle(tbl, uistyle("BackgroundColor", [1.00 0.95 0.75]), "row", warn);
            end
            if ~isempty(done)
                addStyle(tbl, uistyle("FontColor", [0.45 0.45 0.45]), "row", done);
            end
        catch
            % Colouring is a convenience; the Result column says the same.
        end
    end

    function onSearch()
        %ONSEARCH Search (Ctrl+F): list the files below the folder, read the candidates.
        if busy || isempty(rootIds)
            return
        end
        rid = double(rootDd.Value);
        rootName = rootNames(rootIds == rid);
        rootName = rootName(1);
        typedMount = strtrim(string(mountEf.Value));
        if strlength(typedMount) == 0
            uialert(f, "Say where storage location " + rootName + " is on this computer " + ...
                "(""On this computer at""). Nothing was searched.", "Find missing files");
            return
        end
        ra = CarasLabDBApp.fileAccess(typedMount, "", RootName=rootName);
        if ra.State ~= "root_ok"
            uialert(f, ra.Title + newline + newline + ra.Message + newline + newline + ...
                "Nothing was searched.", "Find missing files");
            return
        end
        mount = local_folder(typedMount);
        folder = mount;
        if strlength(strtrim(string(folderEf.Value))) > 0
            folder = local_folder(folderEf.Value);
            if ismissing(folder)
                uialert(f, "The folder " + string(folderEf.Value) + " cannot be found on this " + ...
                    "computer (it may have been moved, or the network drive disconnected). " + ...
                    "Nothing was searched.", "Find missing files");
                return
            end
            if ~startsWith(local_prefix(folder), local_prefix(mount), "IgnoreCase", ispc)
                uialert(f, folder + " is not inside " + mount + ", where storage location " + ...
                    rootName + " is: a file found there could not be recorded in it. " + ...
                    "Nothing was searched.", "Find missing files");
                return
            end
        end

        % The name pattern, checked before anything is read.
        pattern = string(patternEf.Value);
        usePattern = strlength(strtrim(pattern)) > 0;
        caseOpt = {};
        if ignoreCb.Value
            caseOpt = {'ignorecase'};
        end
        nameOk = @(names) true(size(names));
        patternText = "";
        if usePattern
            why = local_patternProblem(pattern);
            if strlength(why) == 0
                try
                    regexp('x', char(pattern), 'once', caseOpt{:});
                catch reErr
                    why = string(reErr.message);
                end
            end
            if strlength(why) > 0
                uialert(f, "The name pattern is not a valid regular expression: " + ...
                    why + ". Nothing was read.", "Find missing files");
                return
            end
            nameOk = @(names) local_nameMatches(names, pattern, caseOpt);
            patternText = "/" + pattern + "/";
            if ignoreCb.Value
                patternText = patternText + " (any case)";
            end
        end

        openRows = find(~[rows.Done] & ~ismember([rows.Kind], "skip"));
        want = unique([rows(openRows).T]);
        if isempty(want)
            uialert(f, "There is nothing left to look for.", "Find missing files", "Icon", "info");
            return
        end

        busy = true;
        t0 = tic;
        last = -Inf;
        listed = struct("Folders", 0, "Files", 0, "Matched", 0, "TooDeep", 0, ...
            "Unreadable", 0, "Current", folder);
        dlg = uiprogressdlg(f, "Title", "Find missing files: listing", "Indeterminate", "on", ...
            "Cancelable", "on", "CancelText", "Stop", ...
            "Message", "Listing the files in " + folder + "…");
        cleanup = onCleanup(@() local_close(dlg)); %#ok<NASGU>

        % 1. List the files, folder by folder.
        try
            [paths, sizes, listed] = local_listFiles(folder, nameOk, @listTick);
        catch listErr
            busy = false;
            local_close(dlg);
            if listErr.identifier == "CarasLabDBApp:searchStopped"
                note = "Search stopped while listing, after " + string(listed.Folders) + ...
                    " folder(s) and " + string(listed.Files) + " file(s) in " + folder + ...
                    " (" + local_duration(toc(t0)) + "): nothing was read, and the results " + ...
                    "below are those of the last search.";
                statusLbl.Text = note;
                statusLbl.Tooltip = note;
            else
                uialert(f, "The search could not finish: " + string(listErr.message) + ...
                    ". Nothing was changed.", "Search failed");
            end
            return
        end
        listedIn = toc(t0);
        fileNames = strings(size(paths));
        for i = 1:numel(paths)
            [~, nm, ext] = fileparts(paths(i));
            fileNames(i) = nm + ext;
        end

        % 2. What has to be read: each candidate once per checksum algorithm.
        need = strings(0, 1);       % "fileIndex|algo"
        sumsOf = containers.Map('KeyType', 'char', 'ValueType', 'any');
        for k = want
            t = targets(k);
            if ~t.Active || ~ismember(t.Algo, ["sha256", "md5"])
                continue
            end
            c = local_candidates(t, sizes, usePattern);
            need = [need; string(c) + "|" + t.Algo]; %#ok<AGROW>
            if isKey(sumsOf, char(t.Algo))
                sumsOf(char(t.Algo)) = [sumsOf(char(t.Algo)), t.Checksum];
            else
                sumsOf(char(t.Algo)) = t.Checksum;
            end
        end
        need = unique(need);
        nNeed = numel(need);
        totalBytes = 0;
        for j = 1:nNeed
            totalBytes = totalBytes + sizes(str2double(extractBefore(need(j), "|")));
        end

        % 3. Read them, with a bar of the bytes read.
        hashes = containers.Map('KeyType', 'char', 'ValueType', 'any');
        unreadable = containers.Map('KeyType', 'char', 'ValueType', 'any');  % index -> why
        nUnreadable = 0;
        firstUnreadable = "";
        stopped = false;
        readSoFar = 0;
        hitsSoFar = 0;
        nDone = 0;                  % candidates read (or found unreadable)
        current = "";
        j = 0;
        tRead = tic;
        if nNeed > 0
            dlg.Title = "Find missing files: reading";
            dlg.Indeterminate = "off";
            dlg.ShowPercentage = "on";
            dlg.Value = 0;
        end
        for j = 1:nNeed
            i = str2double(extractBefore(need(j), "|"));
            algo = extractAfter(need(j), "|");
            current = paths(i);
            try
                readTick(0, true);
                before = dir(char(paths(i)));
                if ~isscalar(before) || double(before.bytes) ~= sizes(i)
                    error("CarasLabDBApp:changedWhileRead", "it changed while it was read");
                end
                h = CarasLabDB.fileChecksum(paths(i), Algo=algo, ...
                    ProgressFcn=@(b) readTick(b, false));
                after = dir(char(paths(i)));
                if ~isscalar(after) || double(after.bytes) ~= sizes(i) ...
                        || after.datenum ~= before.datenum
                    error("CarasLabDBApp:changedWhileRead", "it changed while it was read");
                end
                hashes(char(need(j))) = struct("Hash", h, ...
                    "At", datetime("now", "TimeZone", "local"), "Stamp", before.datenum);
                if ismember(h, sumsOf(char(algo)))
                    hitsSoFar = hitsSoFar + 1;
                end
            catch readErr
                if readErr.identifier == "CarasLabDBApp:searchStopped"
                    stopped = true;
                    break
                end
                unreadable(char(string(i))) = local_readProblem(readErr);
                nUnreadable = nUnreadable + 1;
                if strlength(firstUnreadable) == 0
                    firstUnreadable = paths(i);
                end
            end
            readSoFar = readSoFar + sizes(i);
            nDone = nDone + 1;
        end
        readIn = toc(tRead);
        local_close(dlg);

        % The storage location is looked at again: a share that dropped
        % during the search makes everything not seen unknown, not absent.
        rootNow = CarasLabDBApp.fileAccess(typedMount, "", RootName=rootName);
        rootGone = rootNow.State ~= "root_ok";

        % Why the search did not cover everything, for every file looked for.
        whyParts = strings(1, 0);
        if rootGone
            whyParts(end+1) = "the storage location stopped responding during the search";
        end
        if stopped
            whyParts(end+1) = "the search was stopped before every candidate was read";
        end
        if listed.Unreadable > 0
            whyParts(end+1) = string(listed.Unreadable) + " folder(s) could not be opened";
        end
        if listed.TooDeep > 0
            whyParts(end+1) = string(listed.TooDeep) + " folder(s) deeper than " + ...
                string(local_maxDepth()) + " levels were not looked in";
        end
        incomplete = ~isempty(whyParts);

        % 4. The results, per missing file looked for.
        try
            keep = rows([rows.Done] | ~ismember([rows.T], want));
            fresh = local_emptyRows();
            for k = want
                t = targets(k);
                if ~t.Active || ~ismember(t.Algo, ["sha256", "md5"])
                    fresh(end+1) = local_skipRow(k, t); %#ok<AGROW>
                    continue
                end
                if isnan(t.Size) && ~usePattern
                    r = local_row(k, "none", "No size was recorded for this file, so it is " + ...
                        "looked for by name: give a name pattern (every file whose name " + ...
                        "matches is then read).");
                    r.Label = "Needs a name pattern";
                    fresh(end+1) = r; %#ok<AGROW>
                    continue
                end
                cand = reshape(local_candidates(t, sizes, usePattern), 1, []);
                hitIdx = [];
                unverifiedIdx = [];
                differsIdx = [];
                for i = cand
                    key = char(string(i) + "|" + t.Algo);
                    if isKey(hashes, key)
                        hv = hashes(key);
                        if hv.Hash == t.Checksum
                            hitIdx(end+1) = i; %#ok<AGROW>
                        elseif local_sameName(fileNames(i), t.Name)
                            differsIdx(end+1) = i; %#ok<AGROW>
                        end
                    else
                        unverifiedIdx(end+1) = i; %#ok<AGROW>
                    end
                end
                sameNameOther = setdiff(find(local_sameName(fileNames, t.Name)), cand);
                differsIdx = [differsIdx, reshape(sameNameOther, 1, [])]; %#ok<AGROW>
                c = struct("Verified", numel(hitIdx), "Unverified", numel(unverifiedIdx), ...
                    "Differs", numel(differsIdx), "Incomplete", incomplete, ...
                    "Why", strjoin(whyParts, "; "), "Where", local_shownFolder(folder, mount, rootName));
                [kind, label, text] = CarasLabDBApp.recoveryVerdict(c);

                for n = 1:numel(hitIdx)
                    i = hitIdx(n);
                    hv = hashes(char(string(i) + "|" + t.Algo));
                    rel = local_relative(paths(i), mount);
                    r = local_row(k, "hit", "");
                    r.Abs = paths(i);
                    r.Rel = rel;
                    r.RootId = rid;
                    r.Hash = hv.Hash;
                    r.HashedAt = hv.At;
                    r.Stamp = hv.Stamp;
                    r.Bytes = sizes(i);
                    r.Multi = numel(hitIdx);
                    if rid == t.RootId && (rel == t.Rel || (ispc && strcmpi(rel, t.Rel)))
                        r.Kind = "inplace";
                        r.Label = "Verified match";
                        r.State = "It is back at its original location, with the recorded " + ...
                            "contents. Confirming records that it was found there; nothing " + ...
                            "else changes.";
                    else
                        r = local_registration(db, r, t);
                        if r.Kind == "hit"
                            r.Label = label;
                            if kind == "multiple"
                                r.Label = "Multiple matches (" + string(n) + " of " + ...
                                    string(numel(hitIdx)) + ")";
                            end
                            r.State = text + " " + r.State;
                        end
                    end
                    if incomplete
                        r.State = r.State + " Part of the folder was not searched (" + ...
                            strjoin(whyParts, "; ") + "), so other copies may exist.";
                    end
                    fresh(end+1) = r; %#ok<AGROW>
                end
                if isempty(hitIdx)
                    for n = 1:min(numel(unverifiedIdx), local_maxListed())
                        i = unverifiedIdx(n);
                        r = local_row(k, "possible", "");
                        r.Abs = paths(i);
                        r.Rel = local_relative(paths(i), mount);
                        r.RootId = rid;
                        r.Bytes = sizes(i);
                        r.Label = "Possible match";
                        if isKey(unreadable, char(string(i)))
                            because = "its contents could not be read: " + unreadable(char(string(i)));
                        else
                            because = "the search was stopped before it was read";
                        end
                        r.State = local_fits(t, fileNames(i)) + ", but " + because + ...
                            ". It is not verified, so it cannot be used. Make it readable, " + ...
                            "then search again.";
                        fresh(end+1) = r; %#ok<AGROW>
                    end
                end
                for n = 1:min(numel(differsIdx), local_maxListed())
                    i = differsIdx(n);
                    r = local_row(k, "differs", "");
                    r.Abs = paths(i);
                    r.Rel = local_relative(paths(i), mount);
                    r.RootId = rid;
                    r.Bytes = sizes(i);
                    r.Label = "Different file";
                    if ~isnan(t.Size) && sizes(i) ~= t.Size
                        r.State = "Same name, but a different size (" + local_bytes(sizes(i)) + ...
                            "; the recording has " + local_bytes(t.Size) + "): not this recording.";
                    else
                        r.State = "Same name and size, but different contents (its checksum " + ...
                            "is not the recording's): not this recording. It may have been " + ...
                            "changed since the recording was registered.";
                    end
                    fresh(end+1) = r; %#ok<AGROW>
                end
                if isempty(hitIdx) && isempty(unverifiedIdx)
                    r = local_row(k, kind, text);
                    r.Label = label;
                    if usePattern
                        r.State = r.State + " (Only files named like " + patternText + ...
                            " were considered.)";
                    end
                    fresh(end+1) = r; %#ok<AGROW>
                end
            end
            rows = local_sortRows([keep, fresh]);
            searchedIn = folder;
        catch resultErr
            busy = false;
            local_close(dlg);
            uialert(f, "The results could not be put together: " + string(resultErr.message) + ...
                ". Nothing was changed.", "Search failed");
            return
        end
        busy = false;
        showRows();

        nFound = nnz(ismember([rows.Kind], ["hit", "inplace"]) & ~[rows.Done]);
        if incomplete
            note = "Search incomplete: " + strjoin(whyParts, "; ") + ". ";
        else
            note = "Search complete. ";
        end
        note = note + "Listed " + string(listed.Files) + " file(s) in " + string(listed.Folders) + ...
            " folder(s) in " + searchedIn + " in " + local_duration(listedIn);
        if usePattern
            note = note + "; " + string(listed.Matched) + " named like " + patternText;
        end
        note = note + ". Read " + string(nDone) + " of " + string(nNeed) + ...
            " candidate(s), " + local_bytes(readSoFar) + ", in " + local_duration(readIn) + ...
            ". Found " + string(nFound) + ".";
        if nUnreadable > 0
            note = note + " " + string(nUnreadable) + " file(s) could not be read (e.g. " + ...
                firstUnreadable + ").";
        end
        statusLbl.Text = note;
        statusLbl.Tooltip = note;

        function listTick(soFar)
            %LISTTICK Progress of the listing (called a few times a second): counts so far.
            listed = soFar;
            if dlg.CancelRequested
                error("CarasLabDBApp:searchStopped", "The search was stopped.");
            end
            lines = "Listing the files in " + folder;
            counts = string(soFar.Folders) + " folder(s), " + string(soFar.Files) + " file(s) so far";
            if usePattern
                counts = counts + "; " + string(soFar.Matched) + " named like " + patternText;
            end
            lines(end+1) = counts + " · " + local_duration(toc(t0));
            lines(end+1) = "Now in: " + local_below(soFar.Current, folder);
            dlg.Message = strjoin(lines, newline);
        end

        function readTick(bytesInFile, force)
            %READTICK Progress of the reading (after each chunk): bytes, file, time, finds.
            if dlg.CancelRequested
                error("CarasLabDBApp:searchStopped", "The search was stopped.");
            end
            if ~force && toc(t0) - last < 0.2
                return
            end
            last = toc(t0);
            done = readSoFar + bytesInFile;
            dlg.Value = min(1, done / max(totalBytes, 1));
            took = toc(tRead);
            timing = local_bytes(done) + " of " + local_bytes(totalBytes) + " read · " + ...
                local_duration(took);
            if done > 0 && took >= 2 && totalBytes > done
                timing = timing + " · about " + local_duration((totalBytes - done) * took / done) + " left";
            end
            lines = "Checking file " + string(j) + " of " + string(nNeed) + ": " + ...
                local_below(current, folder);
            lines(end+1) = timing;
            lines(end+1) = "Verified matches so far: " + string(hitsSoFar) + " · listed " + ...
                string(listed.Files) + " file(s) in " + string(listed.Folders) + " folder(s)";
            dlg.Message = strjoin(lines, newline);
        end
    end

    function onPick()
        %ONPICK A verified match was selected: start "When" and the note from what is known.
        r = local_selected(tbl);
        if r == 0 || r > numel(rows) || ~ismember(rows(r).Kind, ["hit", "inplace"]) || rows(r).Done
            return
        end
        t = targets(rows(r).T);
        if rows(r).Kind == "inplace"
            whenHint.Text = "It is at its original location: nothing moved, so this is not used.";
            return
        end
        if isnat(t.GoneSince)
            at = datetime("now", "TimeZone", "local");
            whenHint.Text = "No check has missed it: say when it moved.";
        else
            at = t.GoneSince;
            whenHint.Text = "Starts when it was first not found at its old place (" + ...
                local_when(t.GoneSince) + "): it moved no later than that.";
        end
        datePk.Value = dateshift(at, "start", "day");
        timeEf.Value = char(string(at, "HH:mm"));
        noteEf.Value = char(local_suggestedNote(rows(r), t, rootIds, rootNames));
    end

    function onRecord()
        %ONRECORD Update location… (Ctrl+S): check the file again, confirm, write, sum up.
        if busy
            return
        end
        r = local_selected(tbl);
        if r == 0 || r > numel(rows) || rows(r).Done
            uialert(f, "Select a verified match first (a green row).", "Update location");
            return
        end
        row = rows(r);
        t = targets(row.T);
        switch row.Kind
            case {"hit", "inplace"}
                % below
            case "possible"
                uialert(f, "This is only a possible match: " + row.State + newline + newline + ...
                    "Nothing was changed.", "Not verified");
                return
            case "differs"
                uialert(f, "This file is not the recording: " + row.State + newline + newline + ...
                    "Nothing was changed.", "Not the same file");
                return
            case "gone"
                uialert(f, row.State + newline + newline + "Nothing was changed.", "Update location");
                return
            case "stale"
                uialert(f, row.State, "Search again");
                return
            otherwise
                uialert(f, "Select a verified match first (a green row).", "Update location");
                return
        end

        % The file is looked at again: it must still be there as it was read.
        why = local_stillThere(row);
        if strlength(why) > 0
            for jj = find([rows.T] == row.T & ismember([rows.Kind], ["hit", "inplace"]) & ~[rows.Done])
                if rows(jj).Abs == row.Abs
                    rows(jj).Kind = "stale";
                    rows(jj).Label = "Changed since checked";
                    rows(jj).State = "This file " + why + " since it was checked. Nothing " + ...
                        "was changed. Search again to check it again.";
                end
            end
            showRows();
            uialert(f, "The file at " + row.Abs + " " + why + " since it was checked, so " + ...
                "it cannot be used as it is. Nothing was changed. Search again to check it again.", ...
                "File changed since it was checked");
            return
        end

        from = local_place(t.RootId, t.Rel, rootIds, rootNames);
        to = local_place(row.RootId, row.Rel, rootIds, rootNames);
        algoName = upper(t.Algo);
        if algoName == "SHA256"
            algoName = "SHA-256";
        end
        about = local_about(t);
        if row.Kind == "inplace"
            question = "The recording is back at its original location." + newline + newline + ...
                about + "Location:" + newline + "    " + from + newline + newline + ...
                "Match: verified -- its contents are identical to the recording's (" + ...
                algoName + " checksum, checked " + local_when(row.HashedAt) + ")." + newline + newline + ...
                "Confirm records that the file was found there, so it is no longer listed " + ...
                "as missing. Nothing else changes. The actual experimental file will not be " + ...
                "moved, renamed, modified, or deleted." + newline + newline + ...
                "Technical details: one 'ok' verification of artifact " + t.Id + ".";
            okText = "Confirm";
            titleText = "Confirm file is back";
        else
            at = local_when_from(datePk.Value, timeEf.Value);
            if isnat(at)
                uialert(f, "Give the time as HH:mm, e.g. 14:05, and pick a day.", "Update location");
                return
            end
            if strlength(row.Registered) > 0
                newRow = "its row there, artifact " + row.Registered;
            else
                newRow = "a new artifact row for it there: same event, checksum, size, " + ...
                    "role, format, subject, session and attributes";
            end
            caution = "";
            okText = "Update location";
            if row.Multi > 1
                caution = "Caution: " + string(row.Multi) + " identical copies were found. " + ...
                    "Make sure this is the copy that should be the recording's location; " + ...
                    "the others are left as they are." + newline + newline;
                okText = "Use this copy";
            end
            question = "Update where CarasLabDB expects this recording?" + newline + newline + ...
                about + ...
                "Original location:" + newline + "    " + from + newline + ...
                "New location:" + newline + "    " + to + newline + newline + ...
                "Match: verified -- its contents are identical to the recording's (" + ...
                algoName + " checksum, checked " + local_when(row.HashedAt) + ")." + newline + newline + ...
                caution + ...
                "This will update the file's recorded location in CarasLabDB. The actual " + ...
                "experimental file will not be moved, renamed, modified, or deleted. The " + ...
                "original location stays in the file's history." + newline + newline + ...
                "Technical details -- in one transaction:" + newline + ...
                "  • " + newRow + ";" + newline + ...
                "  • the check just made of it there: ok (" + local_when(row.HashedAt) + ");" + newline + ...
                "  • a 'moved' disposition of the old file (artifact " + t.Id + "), " + ...
                local_when(at) + ". The old row stays active and keeps its lineage.";
            titleText = "Update file location";
        end
        answer = uiconfirm(f, question, titleText, "Options", {char(okText), 'Cancel'}, ...
            "DefaultOption", 2, "CancelOption", 2);
        if string(answer) ~= okText
            return
        end

        % Looked at again after the answer: minutes may have passed.
        why = local_stillThere(row);
        if strlength(why) > 0
            for jj = find([rows.T] == row.T & ismember([rows.Kind], ["hit", "inplace"]) & ~[rows.Done])
                if rows(jj).Abs == row.Abs
                    rows(jj).Kind = "stale";
                    rows(jj).Label = "Changed since checked";
                    rows(jj).State = "This file " + why + " since it was checked. Nothing " + ...
                        "was changed. Search again to check it again.";
                end
            end
            showRows();
            uialert(f, "The file at " + row.Abs + " " + why + " since it was checked, so " + ...
                "it cannot be used as it is. Nothing was changed. Search again to check it again.", ...
                "File changed since it was checked");
            return
        end

        busy = true;
        try
            if row.Kind == "inplace"
                vid = db.addArtifactVerification(ArtifactId=t.Id, Status="ok", ...
                    ObservedChecksum=row.Hash, VerifiedAt=row.HashedAt);
                state = "Confirmed at its original location.";
                summary = "File confirmed at its original location." + newline + newline + ...
                    "Location: " + from + newline + ...
                    "Match: verified (" + algoName + " checksum identical to the recorded one)" + newline + ...
                    "The experimental file was not modified, moved or renamed: it was only read." + ...
                    newline + "History: " + local_checkAudit(db, t.Id, vid);
            else
                note = strtrim(string(noteEf.Value));
                if strlength(note) == 0
                    note = string(missing);
                end
                out = db.recordArtifactMove(t.Id, StorageRootId=row.RootId, ...
                    RelativePath=row.Rel, OccurredAt=at, ObservedChecksum=row.Hash, ...
                    VerifiedAt=row.HashedAt, Note=note);
                state = "Location updated to " + to + ".";
                summary = "File location successfully updated." + newline + newline + ...
                    "Original location: " + from + newline + ...
                    "New location: " + to + newline + ...
                    "Match: verified (" + algoName + " checksum identical to the recorded one)" + newline + ...
                    "The experimental file was not modified, moved or renamed: it was only read." + ...
                    newline + "History: the original location is kept. " + ...
                    local_moveAudit(db, t.Id, out) + newline + newline + ...
                    "Technical details: artifact " + t.Id + " → artifact " + ...
                    out.SuccessorArtifactId + " (new row: " + string(out.Registered) + ...
                    "), disposition " + string(out.DispositionId) + ".";
            end
        catch saveErr
            busy = false;
            uialert(f, "Nothing was changed: " + string(saveErr.message), "Not recorded");
            return
        end
        busy = false;
        nRecorded = nRecorded + 1;
        for jj = find([rows.T] == row.T)
            rows(jj).Done = true;
            if jj == r
                rows(jj).Label = "Recorded";
                rows(jj).State = state;
            else
                rows(jj).Label = "Done";
                rows(jj).State = "The recording's location is recorded (another row).";
            end
        end
        % A file just registered at a path is now the row there for any other
        % missing file with the same bytes.
        for jj = find(~[rows.Done] & [rows.Kind] == "hit")
            label = rows(jj).Label;
            rows(jj) = local_registration(db, rows(jj), targets(rows(jj).T));
            if rows(jj).Kind == "hit"
                rows(jj).Label = label;
            end
        end
        showRows();
        statusLbl.Text = state;
        uialert(f, summary, "File location updated", "Icon", "success");
    end
end

% =============================================================================
function targets = local_noTargets()
    %LOCAL_NOTARGETS An empty list of files to look for.
    targets = struct("Id", {}, "Active", {}, "RootId", {}, "RootName", {}, "Rel", {}, ...
        "Name", {}, "Checksum", {}, "Algo", {}, "Size", {}, "Finding", {}, "GoneSince", {}, ...
        "LastSeen", {}, "Created", {}, "SubjectId", {}, "Session", {}, "Experiment", {});
end

function t = local_target(db, id, allIds, findings, rootIds, rootNames)
    %LOCAL_TARGET One file to look for, with what the database knows of it.
    t = struct("Id", id, "Active", false, "RootId", NaN, "RootName", "", "Rel", "", ...
        "Name", "", "Checksum", "", "Algo", "", "Size", NaN, "Finding", "", ...
        "GoneSince", NaT("TimeZone", "local"), "LastSeen", NaT("TimeZone", "local"), ...
        "Created", NaT("TimeZone", "local"), "SubjectId", "", "Session", "", "Experiment", "");
    hit = find(allIds == id, 1);
    if ~isempty(hit) && hit <= numel(findings)
        t.Finding = findings(hit);
    end
    A = db.getArtifacts(ArtifactId=id, ActiveOnly=true);
    if height(A) == 0
        return
    end
    t.Active = true;
    t.RootId = double(A.storage_root_id(1));
    name = rootNames(rootIds == t.RootId);
    if ~isempty(name)
        t.RootName = name(1);
    end
    t.Rel = local_text(A.relative_path(1));
    t.Name = local_fileName(t.Rel);
    t.Checksum = lower(strtrim(local_text(A.checksum(1))));
    t.Algo = local_text(A.checksum_algo(1));
    t.Size = local_num(A.size_bytes(1));
    t.Created = local_time(A.created_at(1));
    t.SubjectId = local_text(A.subject_id(1));
    [t.Session, t.Experiment] = local_context(db, local_text(A.session_id(1)), ...
        local_text(A.produced_by_event_id(1)));
    [t.GoneSince, t.LastSeen] = local_history(db, id);
end

function [session, experiment] = local_context(db, sessionId, eventId)
    %LOCAL_CONTEXT The session's label and the producing event, for a person ("" if unknown).
    session = "";
    experiment = "";
    try
        if strlength(sessionId) > 0
            S = db.getSessions(SessionId=sessionId);
            if height(S) > 0
                session = local_text(S.label(1));
            end
        end
        if strlength(eventId) > 0
            E = db.getEvents(EventId=eventId, ActiveOnly=false);
            if height(E) > 0
                experiment = local_text(E.event_type(1));
                when = local_time(E.occurred_at(1));
                if ~isnat(when(1))
                    experiment = experiment + ", " + local_when(when(1));
                end
            end
        end
    catch
        % What is shown about the file is a help; a failed lookup leaves it out.
    end
end

function s = local_fileName(rel)
    %LOCAL_FILENAME The last part of a '/'-separated path.
    parts = split(string(rel), "/");
    s = parts(end);
end

function tf = local_sameName(names, name)
    %LOCAL_SAMENAME Whether each of NAMES is NAME, ignoring letter case.
    tf = strlength(name) > 0 & strcmpi(names, name);
end

function c = local_candidates(t, sizes, usePattern)
    %LOCAL_CANDIDATES Indexes of the listed files that could be target T.
    if ~isnan(t.Size)
        c = find(sizes == t.Size);
    elseif usePattern
        c = (1:numel(sizes))';
    else
        c = zeros(0, 1);
    end
end

function s = local_fits(t, fileName)
    %LOCAL_FITS What a candidate has in common with the recording, as a phrase.
    if isnan(t.Size)
        s = "Its name matches the pattern";
    elseif local_sameName(fileName, t.Name)
        s = "Same name and size";
    else
        s = "Same size";
    end
end

function why = local_readProblem(err)
    %LOCAL_READPROBLEM Why a candidate could not be read, as a phrase.
    switch string(err.identifier)
        case "CarasLabDBApp:changedWhileRead"
            why = "it changed while it was read";
        case "CarasLabDB:fileNotReadable"
            why = "it could not be opened (no permission, or in use by another program)";
        case "CarasLabDB:fileNotFound"
            why = "it disappeared during the search";
        otherwise
            why = string(err.message);
    end
end

function why = local_stillThere(row)
    %LOCAL_STILLTHERE "" when the file of ROW is as it was read, else what happened to it.
    if ~isfile(row.Abs)
        why = "is no longer there";
        return
    end
    d = dir(char(row.Abs));
    if ~isscalar(d) || double(d.bytes) ~= row.Bytes
        why = "has changed (its size is not what it was)";
    elseif ~isnan(row.Stamp) && d.datenum ~= row.Stamp
        why = "has changed (it was modified)";
    else
        why = "";
    end
end

function s = local_about(t)
    %LOCAL_ABOUT The lines that say which recording a confirmation is about.
    s = "File: " + t.Name + newline;
    who = "Animal: " + local_or(t.SubjectId, "(not recorded)");
    if strlength(t.Session) > 0
        who = who + "   ·   Session: " + t.Session;
    end
    s = s + who + newline;
    if strlength(t.Experiment) > 0
        s = s + "Experiment: " + t.Experiment + newline;
    end
    s = s + newline;
end

function s = local_or(s, fallback)
    %LOCAL_OR S, or FALLBACK when S is "".
    if strlength(s) == 0
        s = fallback;
    end
end

function s = local_moveAudit(db, id, out)
    %LOCAL_MOVEAUDIT The history row of a move as the database stored it.
    s = "";
    try
        L = db.getArtifactDispositions(ArtifactId=id);
        k = find(double(L.disposition_id) == double(out.DispositionId), 1);
        if isempty(k)
            return
        end
        s = "The move is in its history: recorded " + local_when(local_time(L.recorded_at(k))) + ...
            " under login " + local_or(local_text(L.recorded_login(k)), "(unknown)") + ...
            ", moved no later than " + local_when(local_time(L.occurred_at(k))) + ".";
    catch
        s = "";
    end
end

function s = local_checkAudit(db, id, vid)
    %LOCAL_CHECKAUDIT The check just recorded, as the database stored it.
    s = "a check of the file was added; the earlier checks that did not find it are kept.";
    try
        V = db.getArtifactVerifications(ArtifactId=id);
        k = find(double(V.verification_id) == double(vid), 1);
        if ~isempty(k)
            s = "a check of the file was added (" + local_when(local_time(V.verified_at(k))) + ...
                ", login " + local_or(local_text(V.verified_login(k)), "(unknown)") + ...
                "); the earlier checks that did not find it are kept.";
        end
    catch
    end
end

function s = local_shownFolder(folder, mount, rootName)
    %LOCAL_SHOWNFOLDER The searched folder as "root:path", or "root" for all of it.
    if local_prefix(folder) == local_prefix(mount)
        s = rootName;
    else
        s = rootName + ":" + local_relative(folder, mount);
    end
end

function n = local_maxListed()
    %LOCAL_MAXLISTED How many possible matches or different files are listed per missing file.
    n = 5;
end

function [paths, sizes, counts] = local_listFiles(folder, nameOk, tick)
    %LOCAL_LISTFILES The files below FOLDER (subfolders included) whose name NAMEOK accepts.
    %   One folder at a time, so that TICK(counts) can report progress a few
    %   times a second (and stop the listing by throwing). COUNTS has
    %   Folders and Files (all seen), Matched (kept), Unreadable (folders
    %   that could not be listed), TooDeep (folders below the depth limit,
    %   not listed: a guard against a link that loops back) and Current (the
    %   folder last listed). PATHS and SIZES are columns. The storage-root
    %   marker file is not a candidate.
    counts = struct("Folders", 0, "Files", 0, "Matched", 0, "TooDeep", 0, ...
        "Unreadable", 0, "Current", string(folder));
    stack = {char(folder)};
    depths = 0;
    keptPaths = {};
    keptSizes = {};
    last = tic;
    while ~isempty(stack)
        here = stack{end};
        depth = depths(end);
        stack(end) = [];
        depths(end) = [];
        d = dir(here);
        counts.Folders = counts.Folders + 1;
        counts.Current = string(here);
        if isempty(d)
            counts.Unreadable = counts.Unreadable + 1;   % a readable folder lists . and ..
        else
            names = string({d.name});
            isDir = [d.isdir];
            sub = names(isDir & names ~= "." & names ~= "..");
            if depth < local_maxDepth()
                for k = numel(sub):-1:1
                    stack{end+1} = fullfile(here, char(sub(k))); %#ok<AGROW>
                    depths(end+1) = depth + 1; %#ok<AGROW>
                end
            else
                counts.TooDeep = counts.TooDeep + numel(sub);
            end
            isFile = ~isDir & names ~= ".caraslabdb-root.json";
            fileNames = names(isFile);
            counts.Files = counts.Files + numel(fileNames);
            if ~isempty(fileNames)
                keep = reshape(logical(nameOk(fileNames)), 1, []);
                if any(keep)
                    bytes = [d(isFile).bytes];
                    keptPaths{end+1} = reshape(string(fullfile(here, cellstr(fileNames(keep)))), [], 1); %#ok<AGROW>
                    keptSizes{end+1} = reshape(double(bytes(keep)), [], 1); %#ok<AGROW>
                    counts.Matched = counts.Matched + nnz(keep);
                end
            end
        end
        if toc(last) >= 0.2
            tick(counts);
            last = tic;
        end
    end
    tick(counts);
    paths = strings(0, 1);
    sizes = zeros(0, 1);
    if ~isempty(keptPaths)
        paths = vertcat(keptPaths{:});
        sizes = vertcat(keptSizes{:});
    end
end

function rows = local_emptyRows()
    rows = struct("T", {}, "Kind", {}, "Label", {}, "State", {}, "Abs", {}, "Rel", {}, ...
        "RootId", {}, "Registered", {}, "Hash", {}, "HashedAt", {}, "Stamp", {}, ...
        "Bytes", {}, "Multi", {}, "Done", {});
end

function r = local_row(k, kind, state)
    %LOCAL_ROW One result row about target K.
    %   KIND: pending (not searched), hit / inplace (verified match, at a new
    %   path / at its own), gone (verified, but its row there is recorded
    %   gone), possible (not read to the end), differs (the name, other
    %   contents), none / incomplete (nothing found), stale (changed since it
    %   was read), skip (cannot be looked for).
    r = struct("T", k, "Kind", string(kind), "Label", "", "State", string(state), ...
        "Abs", "", "Rel", "", "RootId", NaN, "Registered", "", "Hash", "", ...
        "HashedAt", NaT("TimeZone", "local"), "Stamp", NaN, "Bytes", NaN, "Multi", 0, ...
        "Done", false);
end

function rows = local_initialRows(targets)
    %LOCAL_INITIALROWS One row per target before any search.
    rows = local_emptyRows();
    for k = 1:numel(targets)
        t = targets(k);
        if ~t.Active || ~ismember(t.Algo, ["sha256", "md5"])
            rows(end+1) = local_skipRow(k, t); %#ok<AGROW>
        elseif isnan(t.Size)
            r = local_row(k, "pending", "No size was recorded for this file: it is looked " + ...
                "for only with a name pattern.");
            r.Label = "Needs a name pattern";
            rows(end+1) = r; %#ok<AGROW>
        else
            r = local_row(k, "pending", "Not searched yet.");
            r.Label = "Not searched yet";
            rows(end+1) = r; %#ok<AGROW>
        end
    end
end

function r = local_skipRow(k, t)
    %LOCAL_SKIPROW The row of a target that cannot be looked for by its contents.
    if ~t.Active
        r = local_row(k, "skip", "This record is no longer current (it was corrected or " + ...
            "withdrawn): there is nothing to look for.");
    else
        r = local_row(k, "skip", "Its checksum (" + t.Algo + ") cannot be computed here, " + ...
            "so it cannot be recognised by its contents: not searched.");
    end
    r.Label = "Cannot be searched";
end

function r = local_registration(db, r, t)
    %LOCAL_REGISTRATION Whether the bytes found at R's path are registered there already.
    r.Kind = "hit";
    r.Registered = "";
    there = db.getArtifacts(StorageRootId=r.RootId, RelativePath=r.Rel, Checksum=t.Checksum, ...
        ActiveOnly=true);
    if height(there) == 0
        r.State = "Updating the location records the move to here.";
        return
    end
    present = db.getArtifacts(StorageRootId=r.RootId, RelativePath=r.Rel, Checksum=t.Checksum, ...
        PresentOnly=true);
    if height(present) == 0
        r.Kind = "gone";
        r.Label = "Needs attention";
        r.State = "Found, but CarasLabDB's record of this file at this location (artifact " + ...
            local_text(there.artifact_id(1)) + ") says it was moved or deleted. Record it " + ...
            "as restored first (File… on the Artifacts tab), then update the location.";
        return
    end
    r.Registered = local_text(present.artifact_id(1));
    r.State = "CarasLabDB already has this file registered here (artifact " + r.Registered + ...
        "); updating the location records the move to it.";
end

function rows = local_sortRows(rows)
    %LOCAL_SORTROWS Rows in target order, verified matches first within a target.
    if isempty(rows)
        return
    end
    rank = 6 * ones(1, numel(rows));
    rank([rows.Kind] == "hit" | [rows.Kind] == "inplace") = 1;
    rank([rows.Kind] == "gone") = 2;
    rank([rows.Kind] == "possible" | [rows.Kind] == "stale") = 3;
    rank([rows.Kind] == "none" | [rows.Kind] == "incomplete" | [rows.Kind] == "pending") = 4;
    rank([rows.Kind] == "differs") = 5;
    [~, order] = sortrows([[rows.T]; rank]');
    rows = rows(order);
end

function T = local_table(rows, targets, rootIds, rootNames, technical)
    %LOCAL_TABLE ROWS as the display table; TECHNICAL adds ids and the full explanation.
    n = numel(rows);
    file = strings(n, 1);
    animal = strings(n, 1);
    expected = strings(n, 1);
    found = strings(n, 1);
    sz = strings(n, 1);
    result = strings(n, 1);
    meaning = strings(n, 1);
    art = strings(n, 1);
    reg = strings(n, 1);
    bytes = strings(n, 1);
    for j = 1:n
        t = targets(rows(j).T);
        art(j) = t.Id;
        file(j) = t.Name;
        animal(j) = t.SubjectId;
        if t.Active
            expected(j) = local_place(t.RootId, t.Rel, rootIds, rootNames);
        end
        if strlength(rows(j).Rel) > 0
            found(j) = local_place(rows(j).RootId, rows(j).Rel, rootIds, rootNames);
        end
        b = rows(j).Bytes;
        if isnan(b)
            b = t.Size;
        end
        if ~isnan(b)
            sz(j) = local_bytes(b);
            bytes(j) = string(sprintf("%d", b));
        end
        result(j) = rows(j).Label;
        meaning(j) = rows(j).State;
        if rows(j).Kind == "pending" && strlength(t.Finding) > 0 && technical
            meaning(j) = meaning(j) + " · " + t.Finding;
        end
        reg(j) = rows(j).Registered;
    end
    if technical
        T = table(file, animal, expected, found, sz, result, meaning, art, reg, bytes, ...
            'VariableNames', {'File', 'Animal', 'Expected at', 'Found at', 'Size', 'Result', ...
            'What this means', 'Artifact', 'Registered as', 'Bytes'});
    else
        T = table(file, animal, expected, found, sz, result, meaning, 'VariableNames', ...
            {'File', 'Animal', 'Expected at', 'Found at', 'Size', 'Result', 'What this means'});
    end
end

function s = local_heading(targets)
    %LOCAL_HEADING The first line: which files are looked for.
    n = numel(targets);
    if n == 1
        s = "Looking for " + local_or(targets(1).Name, "the file of artifact " + targets(1).Id);
        if strlength(targets(1).SubjectId) > 0
            s = s + " (animal " + targets(1).SubjectId + ")";
        end
    else
        s = "Looking for " + string(n) + " missing files";
    end
end

function why = local_patternProblem(pattern)
    %LOCAL_PATTERNPROBLEM Why PATTERN is not a well-formed regular expression ("" when it is).
    %   MATLAB's regexp accepts some malformed patterns without an error (an
    %   unclosed parenthesis, for one), and what it matches then is not
    %   documented. A typo must not quietly leave files out of a search, so
    %   every group and character class is checked to be closed here (an
    %   escaped character, \x, is skipped; a ] right after [ or [^ is part of
    %   the class), before regexp itself is asked. A valid but unusual
    %   pattern refused here can be written with escapes.
    why = "";
    c = char(pattern);
    n = numel(c);
    depth = 0;
    k = 1;
    while k <= n
        ch = c(k);
        if ch == '\'
            if k == n
                why = "it ends with a lone \";
                return
            end
            k = k + 2;
            continue
        elseif ch == '['
            j = k + 1;
            if j <= n && c(j) == '^'
                j = j + 1;
            end
            if j <= n && c(j) == ']'
                j = j + 1;
            end
            closed = false;
            while j <= n
                if c(j) == '\'
                    j = j + 2;
                    continue
                end
                if c(j) == ']'
                    closed = true;
                    break
                end
                j = j + 1;
            end
            if ~closed
                why = "a [ is not closed by a ] (write \[ for a bracket in the name)";
                return
            end
            k = j + 1;
            continue
        elseif ch == '('
            depth = depth + 1;
        elseif ch == ')'
            depth = depth - 1;
            if depth < 0
                why = "a ) closes no ( (write \) for a parenthesis in the name)";
                return
            end
        end
        k = k + 1;
    end
    if depth > 0
        why = "a ( is not closed by a ) (write \( for a parenthesis in the name)";
    end
end

function n = local_maxDepth()
    %LOCAL_MAXDEPTH How many folder levels below the search folder are listed.
    n = 64;
end

function tf = local_nameMatches(names, pattern, caseOpt)
    %LOCAL_NAMEMATCHES Whether each file name matches the regular expression PATTERN.
    hits = regexp(cellstr(names), char(pattern), 'once', caseOpt{:});
    tf = ~cellfun(@isempty, hits);
end

function local_at(component, row, col)
    %LOCAL_AT Put COMPONENT in cell (ROW, COL) of its grid.
    component.Layout.Row = row;
    component.Layout.Column = col;
end

function s = local_duration(seconds)
    %LOCAL_DURATION A time span as "12 s", "3 min 05 s" or "1 h 02 min".
    seconds = max(0, round(seconds));
    if seconds < 60
        s = string(seconds) + " s";
    elseif seconds < 3600
        s = string(floor(seconds / 60)) + " min " + string(sprintf("%02d", mod(seconds, 60))) + " s";
    else
        s = string(floor(seconds / 3600)) + " h " + ...
            string(sprintf("%02d", floor(mod(seconds, 3600) / 60))) + " min";
    end
end

function s = local_bytes(n)
    %LOCAL_BYTES A number of bytes for people: "512 B", "3.4 MiB", "12.1 GiB".
    units = ["B", "KiB", "MiB", "GiB", "TiB"];
    k = 1;
    while n >= 1024 && k < numel(units)
        n = n / 1024;
        k = k + 1;
    end
    if k == 1
        s = string(sprintf("%d", n)) + " B";
    else
        s = string(sprintf("%.1f", n)) + " " + units(k);
    end
end

function s = local_below(path, folder)
    %LOCAL_BELOW PATH as written below FOLDER ("." for FOLDER itself), else in full.
    path = string(path);
    prefix = local_prefix(string(folder));
    if path == string(folder)
        s = ".";
    elseif startsWith(path, prefix)
        s = extractAfter(path, strlength(prefix));
    else
        s = path;
    end
end

function [goneSince, lastSeen] = local_history(db, id)
    %LOCAL_HISTORY When the file's checks stopped finding it, and when one last did.
    %   From the checks of the file (every row describing it), newest
    %   first: GONESINCE is the oldest 'missing' check of the latest unbroken run of
    %   checks that did not find it ('ok'), LASTSEEN the 'ok' check before that run. NaT
    %   for what the history does not say.
    goneSince = NaT("TimeZone", "local");
    lastSeen = NaT("TimeZone", "local");
    try
        V = db.getArtifactVerifications(ArtifactId=id, ByFile=true);
    catch
        return
    end
    if height(V) == 0
        return
    end
    status = local_text(V.status);
    at = local_time(V.verified_at);
    k = 1;
    while k <= numel(status) && status(k) ~= "ok"
        k = k + 1;
    end
    % Only a 'missing' check says the file was not there ('mismatch' found
    % it, an error could not look): the oldest of those in the run.
    for m = k - 1:-1:1
        if status(m) == "missing"
            goneSince = at(m);
            break
        end
    end
    if k <= numel(status)
        lastSeen = at(k);
    end
end

function v = local_firstRoot(targets, rootIds)
    %LOCAL_FIRSTROOT The storage root to look in first: the first target's.
    v = rootIds(1);
    for k = 1:numel(targets)
        if targets(k).Active && any(rootIds == targets(k).RootId)
            v = targets(k).RootId;
            return
        end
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

function s = local_suggestedNote(row, t, rootIds, rootNames)
    %LOCAL_SUGGESTEDNOTE The note a move starts with: what is known, nothing assumed.
    s = "Found by its checksum at " + local_place(row.RootId, row.Rel, rootIds, rootNames) + ...
        " on " + string(row.HashedAt, "yyyy-MM-dd") + ".";
    if ~isnat(t.LastSeen)
        s = s + " Last found at its old path " + local_when(t.LastSeen) + ".";
    else
        s = s + " Never checked ok at its old path (registered " + local_when(t.Created) + ").";
    end
    if ~isnat(t.GoneSince)
        s = s + " Not found there from " + local_when(t.GoneSince) + ".";
    end
end

function at = local_when_from(day, hhmm)
    %LOCAL_WHEN_FROM The date picker's day and an HH:mm text as a local datetime (NaT if invalid).
    at = NaT("TimeZone", "local");
    hm = regexp(char(strtrim(string(hhmm))), '^(\d{1,2}):(\d{2})$', 'tokens', 'once');
    if isempty(hm) || str2double(hm{1}) > 23 || str2double(hm{2}) > 59 || isnat(day)
        return
    end
    at = CarasLabDBApp.wallClockTime(day, str2double(hm{1}), str2double(hm{2}));
end

function s = local_when(t)
    %LOCAL_WHEN A datetime as "yyyy-MM-dd HH:mm" (local), "" for NaT.
    if isnat(t)
        s = "";
        return
    end
    if isempty(t.TimeZone)
        t.TimeZone = "local";
    end
    t.TimeZone = "local";
    s = string(t, "yyyy-MM-dd HH:mm");
end

function r = local_selected(tbl)
    %LOCAL_SELECTED The selected table row, 0 when none.
    r = 0;
    sel = tbl.Selection;
    if ~isempty(sel) && isnumeric(sel)
        r = sel(1);
    end
end

function p = local_mappedPath(rootName)
    %LOCAL_MAPPEDPATH Where this computer's client settings say ROOTNAME is ("" if not mapped).
    p = "";
    try
        s = labclient.Settings.load();
        p = string(labclient.Roots.resolve(rootName, "", s));
    catch
        p = "";
    end
end

function p = local_folder(name)
    %LOCAL_FOLDER The absolute path of an existing folder (on Windows as spelled on disk), or missing.
    p = string(missing);
    name = strtrim(string(name));
    if isempty(name) || ismissing(name) || strlength(name) == 0
        return
    end
    [ok, a] = fileattrib(char(name));
    if ~ok || ~isstruct(a) || ~isscalar(a) || ~a.directory
        return
    end
    p = string(a.Name);
    if ispc && usejava('jvm')
        try
            javaFile = java.io.File(char(p));
            p = string(char(javaFile.getCanonicalPath()));
        catch
            % keep the path as fileattrib reported it
        end
    end
end

function p = local_prefix(folder)
    %LOCAL_PREFIX FOLDER with one trailing separator.
    p = folder;
    if ~endsWith(p, filesep)
        p = p + filesep;
    end
end

function rel = local_relative(path, mount)
    %LOCAL_RELATIVE PATH below the folder MOUNT, with '/' separators.
    rel = extractAfter(path, strlength(local_prefix(mount)));
    if ispc
        rel = replace(rel, "\", "/");
    end
end

function local_close(dlg)
    if isvalid(dlg)
        close(dlg);
    end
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

function v = local_num(x)
    %LOCAL_NUM A fetched number as a double, NaN for NULL.
    if iscell(x)
        x = x{1};
    end
    if isempty(x) || (isstring(x) && ismissing(x))
        v = NaN;
    else
        v = double(x);
    end
    if ~isscalar(v)
        v = NaN;
    end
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
