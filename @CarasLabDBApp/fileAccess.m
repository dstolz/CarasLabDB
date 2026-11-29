function a = fileAccess(mount, rel, opts)
%FILEACCESS Whether a recorded file can be reached on this computer, and if not, why.
%
%   a = CarasLabDBApp.fileAccess(mount, rel)
%   a = CarasLabDBApp.fileAccess(mount, rel, ExpectedBytes=n, RootName="nas-main")
%
%   MOUNT is the folder the file's storage root is at on this computer ("" when
%   the root is not mapped here); REL the file's path below the root, with '/'
%   separators, as the database stores it. Nothing is written and no file is
%   read beyond opening it to see that it can be read. The database is not
%   asked: this is the judgment of what this computer sees, made in the same
%   spirit as tools/verify_artifacts.py, which never records a file as missing
%   while its storage root does not look mounted.
%
%   A has the fields
%       State      one of the codes below
%       Title      one sentence for a person, e.g. "Recording not found at
%                  its expected location."
%       Message    what it means and what to do next, in plain language
%       LocalPath  the file's path on this computer ("" when not known)
%       Folder     the deepest folder of the file's path that exists and can
%                  be listed (where a search starts; "" when none)
%       CanSearch  true when looking for the file elsewhere makes sense: the
%                  storage root is reachable and the file is not readable at
%                  its recorded path
%       Missing    true only for State "missing"
%
%   States. Only "missing" says the file is not there; every other state that
%   is not "present" says what kept this computer from telling:
%       "present"           a file is at the path and can be opened for
%                           reading (its contents are not checked here)
%       "changed"           a file is at the path, but its size is not
%                           ExpectedBytes: it is not the recorded file
%       "missing"           the storage root is reachable, the file's folder
%                           (or the deepest of its folders that is still
%                           there) can be listed, and the file is not in it
%       "not_mapped"        MOUNT is "": where the storage root is on this
%                           computer is not known
%       "unavailable"       MOUNT is not a folder here, or lists nothing at
%                           all: the NAS is not connected or not mounted
%       "root_empty"        MOUNT is a folder with nothing in it, which is
%                           what an unmounted share looks like
%       "wrong_root"        MOUNT holds the marker of another storage root
%                           (.caraslabdb-root.json), with RootName given
%       "folder_unreadable" a folder of the file's path is there but cannot
%                           be listed (no permission): the file may be in it
%       "access_denied"     the file is there but cannot be opened for
%                           reading (no permission, or locked by a program)
%       "not_a_file"        a folder, not a file, is at the path
%       "root_ok"           REL is "": only the storage root was judged, and
%                           it is reachable (the find-files dialog asks this
%                           before it searches)
%
%   ExpectedBytes ([] when not recorded) is compared with the size on disk.
%   RootName ("" to skip) is compared with the storage-root marker.
%
%   See also CARASLABDBAPP/SHOWFILEACCESSDIALOG, CARASLABDBAPP/SHOWFINDFILEDIALOG,
%   LABCLIENT.ROOTS.

    arguments
        mount (1,1) string
        rel (1,1) string
        opts.ExpectedBytes double {mustBeScalarOrEmpty} = []
        opts.RootName (1,1) string = ""
    end

    a = struct("State", "", "Title", "", "Message", "", "LocalPath", "", ...
        "Folder", "", "CanSearch", false, "Missing", false);
    if ismissing(mount)
        mount = "";
    end
    mount = strtrim(mount);
    where = "the storage location";
    if strlength(opts.RootName) > 0
        where = "storage location " + opts.RootName;
    end

    if strlength(mount) == 0
        a.State = "not_mapped";
        a.Title = "This computer does not know where " + where + " is.";
        a.Message = "Say where " + where + " is on this computer (for example Z:\ or " + ...
            "/mnt/nas-main), then check again. Nothing has been reported missing.";
        return
    end

    % ---- the storage root itself ------------------------------------------
    rootState = local_rootState(mount);
    switch rootState
        case "unavailable"
            a.State = "unavailable";
            a.Title = "The storage location cannot be reached from this computer.";
            a.Message = mount + " is not available here: the NAS may be switched off, " + ...
                "disconnected or not mounted. The file has NOT been reported missing. " + ...
                "Reconnect the network drive, then check again.";
            return
        case "unreadable"
            a.State = "unavailable";
            a.Title = "The storage location cannot be opened from this computer.";
            a.Message = mount + " is there but its contents cannot be listed (the share " + ...
                "may be disconnected, or this account may not read it). The file has NOT " + ...
                "been reported missing. Reconnect the network drive or ask the NAS " + ...
                "administrator for access, then check again.";
            return
        case "empty"
            a.State = "root_empty";
            a.Title = "The storage location looks empty on this computer.";
            a.Message = mount + " has nothing in it, which is what a share that is not " + ...
                "mounted looks like. The file has NOT been reported missing. Mount the " + ...
                "network drive, then check again.";
            return
    end
    if strlength(opts.RootName) > 0
        other = local_markerName(mount);
        if ~ismissing(other) && other ~= opts.RootName
            a.State = "wrong_root";
            a.Title = "That folder is another storage location.";
            if other == ""
                a.Message = "The marker file of " + mount + " cannot be read, so it cannot " + ...
                    "be told whether it is " + opts.RootName + ". Choose the folder of " + ...
                    opts.RootName + ".";
            else
                a.Message = mount + " is storage location " + other + ", not " + ...
                    opts.RootName + ". Choose the folder of " + opts.RootName + ".";
            end
            return
        end
    end

    % ---- the file ------------------------------------------------------------
    parts = split(strip(replace(rel, "\", "/"), "/"), "/");
    parts = parts(strlength(parts) > 0);
    if isempty(parts)
        a.State = "root_ok";
        a.Title = "The storage location is reachable.";
        a.Message = mount + " can be listed.";
        return
    end
    p = string(fullfile(char(mount), parts{:}));
    a.LocalPath = p;

    if isfile(p)
        [fid, why] = fopen(char(p), "r");
        if fid < 0
            a.State = "access_denied";
            a.Title = "The file is there, but this computer may not read it.";
            a.Message = "The file at " + p + " could not be opened for reading (" + ...
                string(why) + "): this account may lack permission, or another program " + ...
                "has it locked. Ask the NAS administrator, or close the program, then " + ...
                "check again. Nothing has been changed.";
            return
        end
        fclose(fid);
        if ~isempty(opts.ExpectedBytes) && ~isnan(opts.ExpectedBytes)
            d = dir(char(p));
            if isscalar(d) && double(d.bytes) ~= opts.ExpectedBytes
                a.State = "changed";
                a.Title = "A file is at the expected location, but it is not the recorded one.";
                a.Message = "The file at " + p + " has " + local_count(double(d.bytes)) + ...
                    " bytes; the recording was registered with " + ...
                    local_count(opts.ExpectedBytes) + ". It was changed or replaced since it " + ...
                    "was registered. The original may be elsewhere: Find this file looks " + ...
                    "for it by its contents.";
                a.Folder = string(fileparts(char(p)));
                a.CanSearch = true;
                return
            end
        end
        a.State = "present";
        a.Title = "The file is at its expected location.";
        a.Message = "It can be opened for reading at " + p + ". (Its contents were not " + ...
            "checked: that takes reading the whole file.)";
        a.Folder = string(fileparts(char(p)));
        return
    end
    if isfolder(p)
        a.State = "not_a_file";
        a.Title = "A folder, not the file, is at the expected location.";
        a.Message = p + " is a folder. Find this file looks for the recording by its contents.";
        a.Folder = p;
        a.CanSearch = true;
        return
    end

    % The file is not seen. Before saying it is missing, the folder it would
    % be in (or the deepest of its folders still there) must be listable:
    % a folder that cannot be listed hides its files.
    folder = mount;
    for k = 1:numel(parts) - 1
        next = string(fullfile(char(folder), parts{k}));
        if ~isfolder(next)
            break
        end
        folder = next;
    end
    d = dir(char(folder));
    if isempty(d) && folder ~= mount
        a.State = "folder_unreadable";
        a.Title = "A folder on the way to the file cannot be opened.";
        a.Message = "The folder " + folder + " is there but its contents cannot be listed " + ...
            "(this account may lack permission), so it cannot be told whether the file " + ...
            "is in it. The file has NOT been reported missing. Ask the NAS administrator " + ...
            "for access, then check again.";
        return
    end
    % Looked at again, as the verifier does: a share that dropped just now
    % must not make a file look missing.
    if local_rootState(mount) ~= "ok"
        a.State = "unavailable";
        a.Title = "The storage location stopped responding.";
        a.Message = mount + " stopped being available while the file was looked for. " + ...
            "The file has NOT been reported missing. Reconnect, then check again.";
        return
    end
    if isfile(p)
        a = CarasLabDBApp.fileAccess(mount, rel, ExpectedBytes=opts.ExpectedBytes, ...
            RootName=opts.RootName);
        return
    end
    a.State = "missing";
    a.Missing = true;
    a.Title = "Recording not found at its expected location.";
    a.Message = "The storage location is reachable, but the file is not at " + p + ...
        ". It may have been moved or renamed. Find this file looks for it by its " + ...
        "contents; nothing is changed until you confirm.";
    a.Folder = folder;
    a.CanSearch = true;
end

% -------------------------------------------------------------------------
function s = local_rootState(mount)
    %LOCAL_ROOTSTATE "ok", "unavailable" (no folder), "unreadable" (lists nothing) or "empty".
    if ~isfolder(mount)
        s = "unavailable";
        return
    end
    d = dir(char(mount));
    if isempty(d)
        s = "unreadable";
        return
    end
    names = string({d.name});
    if all(names == "." | names == "..")
        s = "empty";
    else
        s = "ok";
    end
end

function name = local_markerName(mount)
    %LOCAL_MARKERNAME The root named by MOUNT's marker; missing when no marker, "" if unreadable.
    name = string(missing);
    marker = fullfile(char(mount), '.caraslabdb-root.json');
    if ~isfile(marker)
        return
    end
    try
        m = jsondecode(fileread(marker));
        name = string(m.name);
    catch
        name = "";
    end
end

function s = local_count(n)
    %LOCAL_COUNT A whole number with thousands separators: 1,234,567.
    s = string(sprintf("%d", round(n)));
    k = strlength(s) - 3;
    while k > 0 && ~(k == 1 && startsWith(s, "-"))
        s = insertAfter(s, k, ",");
        k = k - 3;
    end
end
