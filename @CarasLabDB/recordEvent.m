function out = recordEvent(obj, eventType, opts)
%RECORDEVENT Write an event, its input edges and its output files once, as one transaction.
%
%   out = recordEvent(db, "analysis", EventId=eid, Digest=d, ...
%           OccurredAt=datetime(2026,11,14,9,30,0,"TimeZone","America/New_York"), ...
%           SessionId=sid, ...
%           Detail=struct("pipeline_name", "my_toolbox/signals", ...
%                         "code_version", "c677202", ...
%                         "parameters", CarasLabDB.jsonText(optionsJson), ...
%                         "started_at", t0, "finished_at", t1, "status", "succeeded"), ...
%           Inputs=struct("artifact_id", {rawId}, "role", {"raw"}), ...
%           Outputs=struct("artifact_id", {aid}, "storage_root_id", {1}, ...
%                          "relative_path", {"G-0421/s1/s1_extract.mat"}, ...
%                          "checksum", {sha256hex}, "size_bytes", {n}, ...
%                          "role", {"lfp"}, "format", {"mat"}))
%
%   For a client that records work while the database may be out of reach:
%   it mints the event's id (and its files' ids) itself, keeps what it
%   means to write, and sends it when it can -- possibly more than once, if
%   a send was cut off after the commit. Sending the same record again is
%   harmless. In one transaction RECORDEVENT:
%     1. Looks for an event with id EventId. One whose
%        attributes.client_digest equals Digest is this same record, sent
%        before: nothing is written (out.Outcome "existing"), and what that
%        send left out is reported again: out.SkippedInputs lists the inputs
%        the event still has no edge to, out.SkippedReplaces the "replaces"
%        rows still not recorded as replaced by the output (so a caller that
%        lost the first answer can still add them). One with another digest,
%        or none, is a different record under that id: CarasLabDB:idConflict,
%        and nothing is written.
%     2. Looks up each output file by (storage root, relative path,
%        checksum), the path compared as the database writes it
%        (lab.fn_normalized_path: 'G-0421\s1\out.mat' is 'G-0421/s1/out.mat').
%        A file already registered with exactly those bytes at that path is
%        not registered again -- a row describes a file once
%        (uq_artifact_file_original): the output keeps the file's active row,
%        out.Unchanged says so, and the event lists the row in
%        attributes.unchanged_outputs. A file whose rows are all withdrawn
%        (retracted, or corrected to describe another file) is refused
%        (CarasLabDB:fileWithdrawn): that row is not reused, and the file
%        cannot be registered a second time.
%     3. Inserts the event (attributes gain client_digest, and
%        unchanged_outputs when there are any) and its detail row.
%     4. Inserts its input edges. An input artifact the database does not
%        have is an error (the foreign key), or with MissingInputs="skip" it
%        is left out and listed in out.SkippedInputs, to be added later with
%        ADDEVENTINPUT(..., IfExists="skip") once the file is registered.
%     5. Inserts the new output files, produced by this event. An output
%        that names no subject or session is filed under the event's; one
%        that names others is refused by the database, never re-filed.
%     6. Records what became of the files the outputs took the place of
%        (lab.artifact_disposition, see ADDARTIFACTDISPOSITION): an output
%        whose "replaces" names the row of the bytes it overwrote at the
%        same path records that row as 'replaced' by it; a file already
%        registered (step 2) that had been recorded as gone is 'restored'.
%        Both happen when the run finished (Detail.finished_at, else
%        OccurredAt). A "replaces" row the database does not have is an
%        error, or with MissingInputs="skip" is listed in out.SkippedReplaces.
%   Any failure rolls the whole transaction back: nothing is half written.
%
%   EventType is "analysis", "recording", "behavior" or "husbandry". Detail holds that
%   type's detail columns, by their names in design_docs/schema.sql:
%     analysis:  pipeline_id, pipeline_name, code_version, parameters,
%                environment, started_at, finished_at, status
%     recording: acquisition_system_code, probe_id, modality,
%                sample_rate_hz, n_channels, duration_s, stimulus_protocol,
%                hardware_config
%     behavior:  task, paradigm, stage, trials_completed, performance, reward
%     husbandry: measure (required, e.g. "weight", "water"), weight_g, water_ml,
%                health_status. A husbandry event is about an animal: it
%                needs SubjectId (or a SessionId, which gives it), and its
%                id and digest make it as safe to send twice as any other.
%   A jsonb value (parameters, environment, hardware_config, Attributes, an
%   output's attributes) is a struct (sent through jsonencode; a NaN or Inf
%   in it is refused, CarasLabDB:invalidJson, never stored as null) or
%   CarasLabDB.jsonText(text) (sent as written). Every datetime must carry
%   a time zone (CarasLabDB:unzonedTime): a record sent later, or from
%   another computer, must not depend on the zone of the computer that
%   sends it. A column ending in _at takes a datetime, never text (which the
%   session's zone would read), and n_channels, trials_completed, size_bytes
%   and storage_root_id a whole number (CarasLabDB:invalidValue): the
%   database would round 64.6 to 65 without a word. A column takes one
%   value: a string array, cell array or other array of more than one
%   element in Detail, Inputs or Outputs is refused (CarasLabDB:scalarExpected).
%
%   Inputs is a struct array with fields artifact_id and, optionally, role.
%   Outputs is a struct array with fields storage_root_id, relative_path
%   and checksum, and optionally artifact_id, checksum_algo, size_bytes,
%   role, format, subject_id, session_id, attributes and replaces (the
%   artifact_id of the earlier bytes at the same path; see step 6). A field outside
%   these lists is an error (CarasLabDB:invalidValue): field names become
%   column names, so they are checked against fixed lists here.
%
%   Required Name=Value:
%       EventId    - the event's id, a uuid the caller minted
%       Digest     - the caller's digest of what it records, 32 to 128
%                    hexadecimal digits (e.g. SHA-256): the same record must
%                    always give the same digest, and a different one a
%                    different digest
%       OccurredAt - when it happened (zoned datetime)
%   Optional Name=Value:
%       SubjectId, SessionId, Notes, Attributes, RecordedBy (a person_id;
%       default: the current person), RecordedAt, Detail, Inputs, Outputs,
%       MissingInputs ("error" | "skip")
%
%   Returns struct OUT:
%       EventId        the event's id
%       Outcome        "inserted", or "existing" when the record was sent before
%       OutputIds      string column, one per output: the row that now
%                      describes that file (its own new row, or the existing one)
%       Unchanged      logical column: the file was registered already
%       SkippedInputs  string column: input artifact ids left out (MissingInputs="skip");
%                      for "existing", the inputs the event has no edge to
%       SkippedReplaces string column: "replaces" rows left out (MissingInputs="skip");
%                      for "existing", those not recorded as replaced by the output
%
%   See also CARASLABDB, ADDANALYSISEVENT, ADDARTIFACT, ADDEVENTINPUT,
%   CARASLABDB.JSONTEXT.

    arguments
        obj (1,1) CarasLabDB
        eventType (1,1) string {mustBeMember(eventType, ["analysis", "recording", "behavior", "husbandry"])}
        opts.EventId (1,1) string
        opts.Digest (1,1) string
        opts.OccurredAt (1,1) datetime
        opts.SubjectId (1,1) string = string(missing)
        opts.SessionId (1,1) string = string(missing)
        opts.Notes (1,1) string = string(missing)
        opts.Attributes = []
        opts.RecordedBy (1,1) string = string(missing)
        opts.RecordedAt (1,1) datetime = NaT
        opts.Detail (1,1) struct = struct()
        opts.Inputs struct = struct("artifact_id", {}, "role", {})
        opts.Outputs struct = struct("storage_root_id", {}, "relative_path", {}, "checksum", {})
        opts.MissingInputs (1,1) string {mustBeMember(opts.MissingInputs, ["error", "skip"])} = "error"
    end

    % ---- check everything before any statement is sent -------------------
    if ~obj.pIsProvided(opts.EventId)
        error("CarasLabDB:invalidValue", "EventId is required: the caller mints the event's id.");
    end
    eventId = obj.pCheckUuid(opts.EventId, "EventId");
    digest = lower(strip(opts.Digest));
    if ismissing(digest) || isempty(regexp(char(digest), '^[0-9a-f]{32,128}$', 'once'))
        error("CarasLabDB:invalidValue", ...
            "Digest must be 32 to 128 hexadecimal digits (got '%s').", opts.Digest);
    end
    local_requireZone(opts.OccurredAt, "OccurredAt");
    local_requireZone(opts.RecordedAt, "RecordedAt");

    detailColumns = CarasLabDB.recordEventColumns(eventType);
    local_onlyFields(opts.Detail, detailColumns, "Detail");
    detail = struct();
    for f = reshape(string(fieldnames(opts.Detail)), 1, [])
        v = opts.Detail.(char(f));
        local_requireOne(v, "Detail." + f);
        local_requireZone(v, "Detail." + f);
        v = CarasLabDB.pColumnValue(f, v, "Detail");   % a time zoned, a count whole
        detail = obj.pSet(detail, f, v);
    end
    if eventType == "analysis" && isfield(detail, "status")
        obj.pCheckMember(detail.status, ["running", "succeeded", "failed"], "Detail.status");
    end

    inputs = cell(1, numel(opts.Inputs));
    local_onlyFields(opts.Inputs, ["artifact_id", "role"], "Inputs");
    for k = 1:numel(opts.Inputs)
        in = opts.Inputs(k);
        if ~isfield(in, "artifact_id") || ~obj.pIsProvided(string(in.artifact_id))
            error("CarasLabDB:invalidValue", "Inputs(%d) has no artifact_id.", k);
        end
        e = struct("artifact_id", obj.pCheckUuid(string(in.artifact_id), "Inputs.artifact_id"));
        if isfield(in, "role")
            local_requireOne(in.role, "Inputs.role");
            e = obj.pSet(e, "role", string(in.role));
        end
        inputs{k} = e;
    end
    inputIds = strings(1, numel(inputs));
    for k = 1:numel(inputs)
        inputIds(k) = inputs{k}.artifact_id;
    end
    if numel(unique(inputIds)) < numel(inputIds)
        error("CarasLabDB:invalidValue", "Inputs names an artifact more than once.");
    end

    outputColumns = ["artifact_id", "storage_root_id", "relative_path", "checksum", ...
        "checksum_algo", "size_bytes", "role", "format", "subject_id", "session_id", "attributes"];
    local_onlyFields(opts.Outputs, [outputColumns, "replaces"], "Outputs");
    outputs = cell(1, numel(opts.Outputs));
    replaces = strings(1, numel(opts.Outputs));
    where = strings(1, numel(opts.Outputs));
    for k = 1:numel(opts.Outputs)
        o = opts.Outputs(k);
        a = struct();
        for f = reshape(string(fieldnames(o)), 1, [])
            v = o.(char(f));
            local_requireOne(v, "Outputs." + f);
            if ischar(v)
                v = string(v);
            end
            v = CarasLabDB.pColumnValue(f, v, "Outputs");   % size_bytes, storage_root_id whole
            a = obj.pSet(a, f, v);
        end
        for f = ["storage_root_id", "relative_path", "checksum"]
            if ~isfield(a, f)
                error("CarasLabDB:invalidValue", "Outputs(%d) has no %s.", k, f);
            end
        end
        if isfield(a, "artifact_id")
            a.artifact_id = obj.pCheckUuid(a.artifact_id, "Outputs.artifact_id");
        end
        if isfield(a, "replaces")
            replaces(k) = obj.pCheckUuid(a.replaces, "Outputs.replaces");
            a = rmfield(a, "replaces");
        end
        if isfield(a, "checksum_algo")
            obj.pCheckMember(a.checksum_algo, ["sha256", "md5", "blake3"], "Outputs.checksum_algo");
        end
        a.checksum = lower(strip(a.checksum));      % as trg_artifact_normalize stores it
        outputs{k} = a;
        where(k) = string(a.storage_root_id) + ":" + a.relative_path;
    end
    % Checked again in the transaction, on the paths as the database writes
    % them (lab.fn_normalized_path), where 'a\b' and 'a/b' are one file.
    if numel(unique(where)) < numel(where)
        error("CarasLabDB:invalidValue", "Outputs names one file (root and path) more than once.");
    end

    % The digest goes into the event's attributes, where step 1 of a later
    % send finds it.
    attrs = obj.pAddJsonMember(opts.Attributes, "client_digest", digest, false);
    % Formatted here, so a value that cannot be written (NaN or Inf in a
    % JSON value: CarasLabDB:invalidJson) fails before any statement is sent.
    CarasLabDB.sqlLiteral(attrs);
    CarasLabDB.pColsVals(detail);
    for k = 1:numel(outputs)
        CarasLabDB.pColsVals(outputs{k});
    end

    fake = struct("EventId", eventId, "OccurredAt", opts.OccurredAt, ...
        "SubjectId", opts.SubjectId, "SessionId", opts.SessionId, "Notes", opts.Notes, ...
        "Attributes", [], "RecordedBy", opts.RecordedBy, "RecordedAt", opts.RecordedAt, ...
        "Supersedes", string(missing));
    base = obj.pEventBase(eventType, fake);

    out = obj.pTransact(@() obj.pRecordEventRows(eventType, base, detail, digest, attrs, ...
        inputs, outputs, replaces, opts.MissingInputs == "skip"));
end

% -------------------------------------------------------------------------
function local_onlyFields(s, allowed, what)
%LOCAL_ONLYFIELDS Refuse a struct field that is not one of ALLOWED.
    bad = setdiff(reshape(string(fieldnames(s)), 1, []), allowed);
    if ~isempty(bad)
        error("CarasLabDB:invalidValue", "%s cannot set %s (allowed: %s).", ...
            what, strjoin(bad, ", "), strjoin(allowed, ", "));
    end
end

function local_requireOne(v, what)
%LOCAL_REQUIREONE Refuse several values where a column takes one (CarasLabDB:scalarExpected).
%   A string array of more than one element is "not given" to pIsProvided,
%   so pSet would leave the column out without a word. A struct (jsonb), a
%   containers.Map or dictionary, JSON text (CarasLabDB.jsonText), a char
%   row and an empty value ("not given") are not lists of values.
    if isempty(v) || isstruct(v) || isa(v, "CarasLabDBJson") || ...
            isa(v, "containers.Map") || isa(v, "dictionary") || (ischar(v) && isrow(v))
        return
    end
    if ~isscalar(v)
        error("CarasLabDB:scalarExpected", ...
            "%s must be scalar: one value, not a %s of size %s. Nothing was written.", ...
            what, class(v), mat2str(size(v)));
    end
end

function local_requireZone(v, what)
%LOCAL_REQUIREZONE Refuse an unzoned datetime (NaT is "not given" and passes).
    if isdatetime(v) && isscalar(v) && ~isnat(v) && isempty(v.TimeZone)
        error("CarasLabDB:unzonedTime", ...
            "%s has no time zone. Give the zone it was read in, e.g. " + ...
            "datetime(..., ""TimeZone"", ""America/New_York"").", what);
    end
end
