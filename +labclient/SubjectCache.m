classdef SubjectCache
    % labclient.SubjectCache  What the database last said about each subject, kept on this computer for a rig that must not wait for it.
    %   A behavior rig decides things about an animal as it starts a
    %   session (is it endpointed? its last weight? its baseline weight?)
    %   and may not wait for, or fail on, a server. The answers are kept in
    %   one JSON file in this computer's client folder
    %   (labclient.DB.folder(), subject_cache.json), per subject id:
    %
    %     the lab.subject_current row: is_endpointed, endpoint_at,
    %       latest_weight_g, latest_weight_at, project (the project id), sex,
    %       species (the code), date_of_birth;
    %     the subject variable "baseline weight" when it is set in g or
    %       without units (taken as g); one in kg or other units is NaN;
    %     the subject's current tags and current variable values
    %       (lab.tag_current, lab.variable_current), for a toolbox to show,
    %       filter and plot by, with when they were read;
    %     as_of, when the database said so.
    %
    %     T = labclient.SubjectCache.status(ids)       % the file only; never the network
    %     [T, asOf] = labclient.SubjectCache.tags(ids)        % the file only
    %     [T, asOf] = labclient.SubjectCache.variables(ids)   % the file only
    %     r = labclient.SubjectCache.refresh(ids, Budget=15)   % ask the database, rewrite the file
    %
    %   status reads only the file, so it is as fast as a file read and the
    %   same with the database off. T has a row per id, in the order given:
    %   subject_id, known (the database had the subject when it was asked),
    %   is_endpointed (false when not known: test known first),
    %   endpoint_at, latest_weight_g, latest_weight_at, project, sex,
    %   species, date_of_birth, baseline_weight_g and as_of. Whatever is not
    %   known is missing: NaN, NaT or missing text. A subject never asked
    %   about has as_of NaT.
    %
    %   tags gives one row per tag a subject carried when it was last
    %   asked: subject_id, tag (as stored, "cohort:a", "tag:pilot"),
    %   display_tag (a bare tag without its "tag:"), namespace, value.
    %   variables gives one row per variable that had a value: subject_id,
    %   variable (the canonical name), label, value (text, exact digits),
    %   value_num (NaN for a text variable), units, value_type ("number" |
    %   "text") and set_at (when that value was set). A subject without
    %   any gives no row; ASOF (a row per id, in the order given) says when
    %   the subject's tags or variables were read, NaT when never: "none"
    %   and "never asked" are told apart by it. labclient.Tags has the
    %   filter grammar for tags held this way.
    %
    %   refresh probes the server first (labclient.DB.connect, bounded by
    %   the settings' ConnectTimeout and by Budget), then reads the rows of
    %   IDS (and the baseline weights) through the backend, merges them into
    %   the file (the entries of other subjects stay) and writes it
    %   atomically, so a reader never sees half a file. It never throws: R
    %   says what happened (Connected, Refreshed, NotFound, Message,
    %   AsOf, TagsRead). It reads the tags and the variable values of the
    %   subjects the database has while the budget lasts; when they could
    %   not be read (TagsRead false) the ones in the file stay as they
    %   were. Nothing is changed when the database cannot be reached. A
    %   subject the database does not have is stored as not found (known
    %   false, as_of set) so a rig can tell "asked, absent" from "never asked".
    %
    %   See also labclient.DB, labclient.Backend.subjectCurrent.

    properties (Constant)
        Format = "caraslabdb-subject-cache/1"
        BaselineVariable = "baseline weight"
        FileName = "subject_cache.json"
    end

    methods (Static)
        function f = file()
            %file  The cache file of this computer.
            f = string(fullfile(labclient.DB.folder(), labclient.SubjectCache.FileName));
        end

        function T = status(ids)
            %status  The cached state of subjects IDS (a table, a row per id in order); reads only the file.
            arguments
                ids (:,1) string
            end
            E = labclient.SubjectCache.readEntries();
            n = numel(ids);
            known = false(n, 1); endpointed = false(n, 1);
            endpointAt = NaT(n, 1, "TimeZone", "local");
            weight = NaN(n, 1); weightAt = NaT(n, 1, "TimeZone", "local");
            project = strings(n, 1); sex = strings(n, 1); species = strings(n, 1);
            project(:) = missing; sex(:) = missing; species(:) = missing;
            dob = NaT(n, 1); baseline = NaN(n, 1); asOf = NaT(n, 1, "TimeZone", "local");
            for k = 1:n
                if ~isKey(E, char(ids(k))); continue; end
                e = E(char(ids(k)));
                asOf(k) = labclient.SubjectCache.timeFrom(e.as_of);
                baseline(k) = labclient.SubjectCache.numberFrom(e.baseline_weight_g);
                known(k) = e.found;
                if ~e.found; continue; end
                endpointed(k) = e.is_endpointed;
                endpointAt(k) = labclient.SubjectCache.timeFrom(e.endpoint_at);
                weight(k) = labclient.SubjectCache.numberFrom(e.latest_weight_g);
                weightAt(k) = labclient.SubjectCache.timeFrom(e.latest_weight_at);
                project(k) = labclient.SubjectCache.textFrom(e.project);
                sex(k) = labclient.SubjectCache.textFrom(e.sex);
                species(k) = labclient.SubjectCache.textFrom(e.species);
                dob(k) = labclient.SubjectCache.dateFrom(e.date_of_birth);
            end
            T = table(ids, known, endpointed, endpointAt, weight, weightAt, project, sex, species, dob, ...
                baseline, asOf, 'VariableNames', {'subject_id', 'known', 'is_endpointed', 'endpoint_at', ...
                'latest_weight_g', 'latest_weight_at', 'project', 'sex', 'species', 'date_of_birth', ...
                'baseline_weight_g', 'as_of'});
        end

        function [T, asOf] = tags(ids)
            %tags  The tags subjects IDS carried when the database was last asked (a row per tag); reads only the file.
            %   ASOF: when each id's tags were read (NaT when never).
            arguments
                ids (:,1) string
            end
            E = labclient.SubjectCache.readEntries();
            asOf = NaT(numel(ids), 1, "TimeZone", "local");
            who = strings(0, 1);
            tag = strings(0, 1);
            for k = 1:numel(ids)
                if ~isKey(E, char(ids(k))); continue; end
                e = E(char(ids(k)));
                asOf(k) = labclient.SubjectCache.timeFrom(e.tags_as_of);
                t = reshape(e.tags, [], 1);
                who = [who; repmat(ids(k), numel(t), 1)]; %#ok<AGROW>
                tag = [tag; t]; %#ok<AGROW>
            end
            [ns, value] = labclient.Tags.parts(tag);
            T = table(who, tag, reshape(labclient.Tags.display(tag), [], 1), reshape(ns, [], 1), reshape(value, [], 1), ...
                'VariableNames', {'subject_id', 'tag', 'display_tag', 'namespace', 'value'});
        end

        function [T, asOf] = variables(ids)
            %variables  The variable values subjects IDS had when the database was last asked (a row per value); reads only the file.
            %   ASOF: when each id's variables were read (NaT when never).
            arguments
                ids (:,1) string
            end
            E = labclient.SubjectCache.readEntries();
            asOf = NaT(numel(ids), 1, "TimeZone", "local");
            who = strings(0, 1);
            vals = labclient.SubjectCache.noValues();
            for k = 1:numel(ids)
                if ~isKey(E, char(ids(k))); continue; end
                e = E(char(ids(k)));
                asOf(k) = labclient.SubjectCache.timeFrom(e.variables_as_of);
                v = reshape(e.variables, [], 1);
                who = [who; repmat(ids(k), numel(v), 1)]; %#ok<AGROW>
                vals = [vals; v]; %#ok<AGROW>
            end
            n = numel(vals);
            col = @(f) reshape(string({vals.(f)}), n, 1);
            setAt = NaT(n, 1, "TimeZone", "local");
            for k = 1:n
                setAt(k) = labclient.SubjectCache.timeFrom(vals(k).set_at);
            end
            T = table(who, col("variable"), col("label"), col("value"), reshape([vals.value_num], n, 1), ...
                col("units"), col("value_type"), setAt, 'VariableNames', {'subject_id', 'variable', 'label', ...
                'value', 'value_num', 'units', 'value_type', 'set_at'});
        end

        function r = refresh(ids, opts)
            %refresh  Ask the database about subjects IDS and rewrite the cache file; never throws.
            %   R: Connected (the database answered), Refreshed (subjects
            %   stored), NotFound (ids the database does not have), Message,
            %   AsOf (text of the time the answers are from, "" when none),
            %   TagsRead (the subjects' tags and variable values were read
            %   too; false leaves the ones in the file as they were).
            arguments
                ids (:,1) string
                opts.Budget (1,1) double {mustBePositive} = 15
            end
            r = struct("Connected", false, "Refreshed", 0, "NotFound", strings(0, 1), "Message", "", "AsOf", "", ...
                "TagsRead", false);
            try
                ids = unique(strtrim(ids(strlength(strtrim(ids)) > 0)), "stable");
                t0 = tic;
                s = labclient.Settings.load();
                if ~labclient.Sync.enabled(s)
                    r.Message = "The lab database is turned off on this computer.";
                    return
                end
                b = labclient.DB.connect(MaxWait=max(2, min(opts.Budget, s.ConnectTimeout)));
                if isempty(b)
                    r.Message = labclient.DB.status().Message;
                    return
                end
                r.Connected = true;
                if isempty(ids)
                    r.Message = "No subject was asked about.";
                    return
                end
                asOf = labclient.Bundles.now();
                T = b.subjectCurrent(ids);
                baseline = [];
                if toc(t0) < opts.Budget
                    try
                        baseline = b.variableValues(labclient.SubjectCache.BaselineVariable, "subject");
                    catch ME
                        if endsWith(string(ME.identifier), ":Unreachable"); rethrow(ME); end
                        baseline = [];   % no such variable, or not readable: the baselines stay as they were
                        r.Message = "The baseline weights could not be read: " + string(ME.message);
                    end
                else
                    r.Message = "The time budget ran out before the baseline weights were asked for.";
                end
                tagsOf = [];
                valuesOf = [];
                have = ids;
                if ~isempty(T) && height(T) > 0
                    have = ids(ismember(ids, string(T.subject_id)));
                else
                    have = have([]);
                end
                if toc(t0) < opts.Budget
                    try
                        tagsOf = b.entityTags("subject", have);
                        valuesOf = b.entityVariables("subject", have);
                        r.TagsRead = true;
                    catch ME
                        if endsWith(string(ME.identifier), ":Unreachable"); rethrow(ME); end
                        tagsOf = [];
                        valuesOf = [];   % not readable: the tags and variables stay as they were
                        r.Message = strtrim(r.Message + " The tags and variables could not be read: " + string(ME.message));
                    end
                else
                    r.Message = strtrim(r.Message + " The time budget ran out before the tags and variables were asked for.");
                end
                E = labclient.SubjectCache.readEntries();   % again: another MATLAB may have written since
                for id = reshape(ids, 1, [])
                    old = labclient.SubjectCache.blank(id);
                    if isKey(E, char(id)); old = E(char(id)); end
                    e = labclient.SubjectCache.blank(id);
                    e.as_of = asOf;
                    e.tags = old.tags;
                    e.tags_as_of = old.tags_as_of;
                    e.variables = old.variables;
                    e.variables_as_of = old.variables_as_of;
                    if r.TagsRead
                        e.tags = reshape(string(tagsOf.tag(string(tagsOf.entity_id) == id)), [], 1);
                        e.tags_as_of = asOf;
                        e.variables = labclient.SubjectCache.valuesFrom(valuesOf(string(valuesOf.entity_id) == id, :));
                        e.variables_as_of = asOf;
                    end
                    row = [];
                    if ~isempty(T) && height(T) > 0
                        row = find(string(T.subject_id) == id, 1);
                    end
                    if isempty(row)
                        r.NotFound(end + 1, 1) = id; %#ok<AGROW>
                        e.baseline_weight_g = old.baseline_weight_g;
                    else
                        e.found = true;
                        e.is_endpointed = labclient.SubjectCache.flagFrom(T.is_endpointed(row));
                        e.endpoint_at = labclient.SubjectCache.timeText(T.endpoint_at(row));
                        e.latest_weight_g = labclient.SubjectCache.numberFrom(T.latest_weight_g(row));
                        e.latest_weight_at = labclient.SubjectCache.timeText(T.latest_weight_at(row));
                        e.project = labclient.SubjectCache.textFrom(T.project_id(row));
                        e.sex = labclient.SubjectCache.textFrom(T.sex(row));
                        e.species = labclient.SubjectCache.textFrom(T.species_code(row));
                        e.date_of_birth = labclient.SubjectCache.dateText(T.date_of_birth(row));
                        e.baseline_weight_g = old.baseline_weight_g;
                    end
                    if istable(baseline)
                        j = find(string(baseline.entity_id) == id, 1);
                        e.baseline_weight_g = NaN;
                        if ~isempty(j)
                            e.baseline_weight_g = labclient.SubjectCache.baselineOf(baseline, j);
                        end
                    end
                    E(char(id)) = e;
                    r.Refreshed = r.Refreshed + 1;
                end
                labclient.SubjectCache.writeEntries(E);
                r.AsOf = asOf;
                if r.Message == ""
                    r.Message = sprintf("%d subject(s) refreshed, %d not in the database.", r.Refreshed, numel(r.NotFound));
                end
            catch ME
                if endsWith(string(ME.identifier), ":Unreachable") || contains(lower(string(ME.message)), ...
                        ["timeout", "timed out", "connection"])
                    try
                        labclient.DB.lost(ME.message);
                    catch
                    end
                end
                r.Message = "The subjects could not be refreshed: " + string(ME.message);
            end
        end
    end

    methods (Static, Access = private)
        function e = blank(id)
            e = struct("subject_id", string(id), "found", false, "as_of", "", "is_endpointed", false, ...
                "endpoint_at", "", "latest_weight_g", NaN, "latest_weight_at", "", "project", "", ...
                "sex", "", "species", "", "date_of_birth", "", "baseline_weight_g", NaN, ...
                "tags", strings(0, 1), "tags_as_of", "", "variables", labclient.SubjectCache.noValues(), ...
                "variables_as_of", "");
        end

        function v = noValues()
            %noValues  No variable values: the struct array an entry's variables are kept as.
            v = struct("variable", {}, "label", {}, "value", {}, "value_num", {}, "units", {}, "value_type", {}, ...
                "set_at", {});
            v = reshape(v, 0, 1);
        end

        function v = valuesFrom(T)
            %valuesFrom  The rows of an entityVariables answer as an entry's variables.
            v = labclient.SubjectCache.noValues();
            for k = 1:height(T)
                x = struct("variable", labclient.SubjectCache.textFrom(T.variable(k)), ...
                    "label", labclient.SubjectCache.textFrom(T.label(k)), ...
                    "value", labclient.SubjectCache.textFrom(T.value(k)), ...
                    "value_num", labclient.SubjectCache.numberFrom(T.value_num(k)), ...
                    "units", labclient.SubjectCache.textFrom(T.units(k)), ...
                    "value_type", labclient.SubjectCache.textFrom(T.value_type(k)), ...
                    "set_at", labclient.SubjectCache.timeText(T.set_at(k)));
                if x.label == ""; x.label = x.variable; end
                if x.value_type == ""
                    x.value_type = "text";
                    if ~isnan(x.value_num); x.value_type = "number"; end
                end
                if x.value == "" && ~isnan(x.value_num); x.value = string(x.value_num); end
                v(end + 1, 1) = x; %#ok<AGROW>
            end
        end

        function v = valuesRead(x)
            %valuesRead  An entry's variables as the JSON file holds them (a struct, a struct array, or cells of structs).
            v = labclient.SubjectCache.noValues();
            if isstruct(x); x = num2cell(reshape(x, [], 1)); end
            if ~iscell(x); return; end
            for k = 1:numel(x)
                s = x{k};
                if ~isstruct(s) || ~isfield(s, "variable") || isempty(s.variable); continue; end
                y = struct("variable", string(s.variable), "label", "", "value", "", "value_num", NaN, "units", "", ...
                    "value_type", "text", "set_at", "");
                for fn = ["label" "value" "units" "value_type" "set_at"]
                    if isfield(s, fn) && ~isempty(s.(fn)); y.(fn) = string(s.(fn)); end
                end
                if isfield(s, "value_num"); y.value_num = labclient.SubjectCache.numberFrom(s.value_num); end
                if y.label == ""; y.label = y.variable; end
                v(end + 1, 1) = y; %#ok<AGROW>
            end
        end

        function E = readEntries()
            %readEntries  The cache file as a containers.Map of subject id to entry (empty when none or unreadable).
            E = containers.Map('KeyType', 'char', 'ValueType', 'any');
            f = labclient.SubjectCache.file();
            if ~isfile(f); return; end
            x = readJsonFile(f, ErrorOnFail=false);
            if ~isstruct(x) || ~isfield(x, "subjects") || isempty(x.subjects) || ~isstruct(x.subjects); return; end
            for k = 1:numel(x.subjects)
                s = x.subjects(k);
                if ~isfield(s, "subject_id") || isempty(s.subject_id); continue; end
                e = labclient.SubjectCache.blank(string(s.subject_id));
                for fn = reshape(string(fieldnames(e)), 1, [])
                    if ~isfield(s, fn) || isempty(s.(fn)); continue; end
                    v = s.(fn);
                    switch fn
                        case "found";                                       e.(fn) = logical(v);
                        case "is_endpointed";                               e.(fn) = logical(v);
                        case {"latest_weight_g", "baseline_weight_g"};      e.(fn) = double(v);
                        case "tags";                                        e.(fn) = reshape(string(v), [], 1);
                        case "variables";                                   e.(fn) = labclient.SubjectCache.valuesRead(v);
                        otherwise;                                          e.(fn) = string(v);
                    end
                end
                E(char(e.subject_id)) = e;
            end
        end

        function writeEntries(E)
            ks = keys(E);
            rows = cell(1, numel(ks));
            for k = 1:numel(ks)
                e = E(ks{k});
                e.subject_id = char(e.subject_id);
                for fn = ["as_of" "endpoint_at" "latest_weight_at" "project" "sex" "species" "date_of_birth" ...
                        "tags_as_of" "variables_as_of"]
                    e.(fn) = char(e.(fn));
                end
                e.tags = reshape(cellstr(e.tags), [], 1);   % a cell: one tag is written as a list too
                vars = cell(numel(e.variables), 1);
                for j = 1:numel(e.variables)
                    x = e.variables(j);
                    for fn = ["variable" "label" "value" "units" "value_type" "set_at"]
                        x.(fn) = char(x.(fn));
                    end
                    vars{j} = x;
                end
                e.variables = vars;
                rows{k} = e;
            end
            x = struct("format", labclient.SubjectCache.Format, "written_at", char(labclient.Bundles.now()), ...
                "subjects", {rows});
            writeJsonFile(labclient.SubjectCache.file(), x);
        end

        function v = baselineOf(T, j)
            %baselineOf  The number of row J of a variableValues table (value_num, else the text read as a number), in g.
            %   NaN when the row's units are other than g (kg is never converted).
            v = NaN;
            if ismember("units", string(T.Properties.VariableNames))
                u = string(T.units(j));
                if ~(ismissing(u) || strlength(u) == 0 || u == "g")
                    return
                end
            end
            if ismember("value_num", string(T.Properties.VariableNames))
                v = labclient.SubjectCache.numberFrom(T.value_num(j));
            end
            if isnan(v) && ismember("value", string(T.Properties.VariableNames))
                v = labclient.SubjectCache.numberFrom(T.value(j));
            end
        end

        function v = numberFrom(x)
            %numberFrom  X (a number, numeric text, [] or missing) as a double, NaN when it is none.
            v = NaN;
            if isempty(x); return; end
            if isstring(x) || ischar(x) || iscellstr(x)
                x = str2double(string(x));
            end
            if isnumeric(x) && isscalar(x)
                v = double(x);
            end
        end

        function t = textFrom(x)
            %textFrom  X as a string; "" for [] and missing.
            t = "";
            if isempty(x); return; end
            if iscell(x); x = x{1}; end
            t = string(x);
            if ismissing(t); t = ""; end
        end

        function tf = flagFrom(x)
            tf = false;
            if isempty(x) || (isnumeric(x) && isnan(x)); return; end
            if isstring(x) || ischar(x); x = any(lower(string(x)) == ["true" "t" "1"]); end
            tf = logical(x(1));
        end

        function t = timeText(x)
            %timeText  A datetime (zoned or not; an unzoned one is this computer's) as labclient.Bundles text, "" for none.
            t = "";
            if isempty(x) || (isstring(x) && ismissing(x)); return; end
            if ~isdatetime(x)
                try
                    x = datetime(string(x), "TimeZone", "UTC");
                catch
                    return
                end
            end
            if isnat(x); return; end
            if isempty(x.TimeZone); x.TimeZone = "local"; end
            t = labclient.Bundles.timeText(x);
        end

        function t = dateText(x)
            %dateText  A date as yyyy-MM-dd, "" for none.
            t = "";
            if isempty(x) || (isstring(x) && ismissing(x)); return; end
            if ~isdatetime(x)
                try
                    x = datetime(string(x), "InputFormat", "yyyy-MM-dd");
                catch
                    return
                end
            end
            if isnat(x); return; end
            x.TimeZone = "";
            x.Format = "yyyy-MM-dd";
            t = string(x);
        end

        function dt = timeFrom(txt)
            %timeFrom  Text from timeText as a datetime in this computer's zone (NaT for "").
            dt = NaT("TimeZone", "local");
            txt = string(txt);
            if isempty(txt) || txt == ""; return; end
            try
                dt = datetime(txt, "InputFormat", labclient.Bundles.TimeFormat, "TimeZone", "local");
            catch
            end
        end

        function dt = dateFrom(txt)
            dt = NaT;
            txt = string(txt);
            if isempty(txt) || txt == ""; return; end
            try
                dt = datetime(txt, "InputFormat", "yyyy-MM-dd");
            catch
            end
        end
    end
end
