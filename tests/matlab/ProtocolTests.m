classdef (SharedTestFixtures = {LabScratchDb}) ProtocolTests < matlab.unittest.TestCase
%PROTOCOLTESTS Tests of the CarasLabDB methods for the breeding colony and IACUC protocols.
%
%   results = runtests("tests/matlab/ProtocolTests.m")
%   results = runtests("tests/matlab", Tag="NoDatabase")  % no server needed
%
%   Covered: getBreederPairs, getLitters, getProtocols (with is_expired),
%   assignProtocol, withdrawProtocolAssignment, getProtocolAssignments
%   (CurrentOnly) and getProtocolUsage; a birth's LitterId= held to
%   lab.litter; the database's refusals (the protocol a subject is on
%   already, an earlier date, an assignment withdrawn twice) reaching the
%   caller with the database's message; the integrity check of a live
%   subject on an expired protocol; a subject rename carrying the protocol
%   log; and the checks made in MATLAB before any SQL is sent.
%
%   Like VARIABLETESTS, the tests tagged "Database" run against the scratch
%   database of the shared fixture LABSCRATCHDB (opt-in; see "help
%   LabScratchDb") and are reported as Incomplete without it; the
%   "NoDatabase" ones check input validation and the SQL sent, against
%   RECORDINGCONNECTION. The pairs, litters and protocols are written in SQL
%   by the member login (lab_rw may insert them); every code is made unique
%   with the fixture's counter.
%
%   See also VARIABLETESTS, SCANDIRECTORYTESTS, LABSCRATCHDB, RECORDINGCONNECTION.

    properties
        Fx      % the LabScratchDb shared fixture
    end

    properties (Constant)
        Me = "'00000000-0000-0000-0000-000000000001'::uuid"
    end

    methods (TestClassSetup)
        function getFixture(tc)
            tc.Fx = tc.getSharedTestFixtures("LabScratchDb");
        end
    end

    % =====================================================================
    % Without a database
    % =====================================================================
    methods (Test, TestTags = {'NoDatabase'})
        function invalidInputSendsNoSql(tc)
            % A blank reason, attributes that are not a JSON object, a
            % missing subject or protocol and an id that is not a whole
            % number fail before any statement is sent.
            [db, conn] = ProtocolTests.recordingDb();
            tc.verifyError(@() db.withdrawProtocolAssignment(5, "   "), "CarasLabDB:reasonRequired");
            tc.verifyError(@() db.withdrawProtocolAssignment(5, string(missing)), ...
                "CarasLabDB:reasonRequired");
            tc.verifyError(@() db.assignProtocol("S-1", "R-1", Attributes="{}"), "CarasLabDB:invalidValue");
            tc.verifyError(@() db.assignProtocol("S-1", "R-1", Attributes=[1 2]), "CarasLabDB:invalidValue");
            tc.verifyError(@() db.assignProtocol(string(missing), "R-1"), "CarasLabDB:invalidValue");
            tc.verifyError(@() db.assignProtocol("S-1", string(missing)), "CarasLabDB:invalidValue");
            tc.verifyError(@() db.withdrawProtocolAssignment(1.5, "x"), ?MException);
            tc.verifyEmpty(conn.Log, "SQL was sent: " + strjoin(conn.Log, newline));
        end

        function statementsAreSentAsDocumented(tc)
            % The SQL of each method. The fake connection returns no rows,
            % so a write ends in an error after its statement was recorded.
            [db, conn] = ProtocolTests.recordingDb();
            me = ProtocolTests.Me;
            want = {
                @() db.assignProtocol("S-1", "R-JUN-22-31")
                "SELECT lab.fn_assign_protocol('S-1', 'R-JUN-22-31', NULL, NULL, NULL, " + me + ...
                    ") AS assignment_id;"
                @() db.assignProtocol("S-1", "R-JUN-22-31", AssignedOn=datetime(2026, 3, 2), ...
                        Note="it's", Attributes=struct("import", struct("row", 7)))
                "SELECT lab.fn_assign_protocol('S-1', 'R-JUN-22-31', '2026-03-02'::date, 'it''s', " + ...
                    "'{""import"":{""row"":7}}'::jsonb, " + me + ") AS assignment_id;"
                @() db.assignProtocol("S-1", "R-1", Attributes=CarasLabDB.jsonText('{"a": 1.50}'), ...
                        AssignedBy="00000000-0000-0000-0000-0000000000b2")
                "'{""a"": 1.50}'::jsonb, '00000000-0000-0000-0000-0000000000b2'::uuid) AS assignment_id;"
                @() db.withdrawProtocolAssignment(42, "wrong animal")
                "SELECT lab.fn_withdraw_protocol_assignment(42::bigint, 'wrong animal', " + me + ...
                    ") AS withdrawal_id;"
                @() db.getProtocolAssignments()
                "SELECT * FROM lab.protocol_assignment_current ORDER BY subject_id, assignment_id"
                @() db.getProtocolAssignments(SubjectId="S-1", ProtocolCode="R-1", CurrentOnly=false)
                "SELECT * FROM lab.protocol_assignment_history WHERE subject_id = 'S-1' AND " + ...
                    "protocol_code = 'R-1' ORDER BY subject_id, assignment_id"
                @() db.getProtocolUsage(ProtocolCode="R-1")
                "SELECT * FROM lab.protocol_usage WHERE protocol_code = 'R-1' ORDER BY protocol_code, " + ...
                    "species_code"
                @() db.getProtocols(Code="R-1")
                "SELECT p.*, lab.fn_protocol_expired(p.expires_on) AS is_expired FROM lab.protocol p " + ...
                    "WHERE code = 'R-1' ORDER BY p.code"
                @() db.getBreederPairs(PairCode="A", SubjectId="BF-1")
                "SELECT * FROM lab.breeder_pair WHERE (dam_subject_id = 'BF-1' OR sire_subject_id = " + ...
                    "'BF-1') AND pair_code = 'A' ORDER BY pair_code"
                @() db.getLitters(PairCode="A")
                "SELECT * FROM lab.litter WHERE pair_code = 'A' ORDER BY pair_code, litter_number, litter_id"};
            for i = 1:2:numel(want)
                conn.clearLog();
                try
                    want{i}();
                catch
                    % only the statement matters here
                end
                tc.assertNotEmpty(conn.Log, func2str(want{i}));
                tc.verifySubstring(conn.Log(1), want{i + 1}, func2str(want{i}));
            end
        end

        function fetchedWritesAreInTransactionsAndReadsAreBare(tc)
            % As VariableTests checks for the other methods: a fetched write
            % runs inside a transaction, and a read has no trailing semicolon.
            [db, conn] = ProtocolTests.recordingDb();
            calls = {
                @() db.assignProtocol("S-1", "R-1")
                @() db.withdrawProtocolAssignment(42, "wrong animal")
                @() db.getProtocolAssignments(CurrentOnly=false)
                @() db.getProtocolUsage()
                @() db.getProtocols()
                @() db.getBreederPairs(SubjectId="BF-1")
                @() db.getLitters()};
            for i = 1:numel(calls)
                conn.clearLog();
                try
                    calls{i}();
                catch
                    % only what was sent matters here
                end
                tc.assertNotEmpty(conn.Log, func2str(calls{i}));
                for k = find(conn.LogVia == "fetch")'
                    sql = conn.Log(k);
                    if contains(sql, ["fn_assign_protocol(", "fn_withdraw_protocol_assignment("])
                        tc.verifyTrue(conn.LogInTransaction(k), ...
                            "a write fetched outside a transaction: " + sql);
                    else
                        tc.verifyFalse(endsWith(strtrim(sql), ";"), ...
                            "a read sent with a trailing semicolon: " + sql);
                    end
                end
            end
            tc.verifyEqual(string(conn.AutoCommit), "on");
        end

        function callerTextStaysInsideLiterals(tc)
            % No identifier is built from caller text.
            [db, conn] = ProtocolTests.recordingDb();
            bad = "x'); DROP TABLE lab.protocol_assignment; --";
            calls = {
                @() db.assignProtocol(bad, bad, Note=bad)
                @() db.withdrawProtocolAssignment(42, bad)
                @() db.getProtocolAssignments(SubjectId=bad, ProtocolCode=bad)
                @() db.getProtocolUsage(ProtocolCode=bad, SpeciesCode=bad)
                @() db.getProtocols(Code=bad)
                @() db.getBreederPairs(PairCode=bad, SubjectId=bad)
                @() db.getLitters(LitterId=bad, PairCode=bad)};
            for i = 1:numel(calls)
                try
                    calls{i}();
                catch
                    % The fake connection returns empty results; only the SQL matters.
                end
            end
            tc.assertSize(conn.Log, [numel(calls) 1]);
            tc.verifyTrue(all(contains(conn.Log, "DROP TABLE lab.protocol_assignment")), ...
                "the hostile text was sent");
            for sql = conn.Log'
                outside = regexprep(sql, "E?'(?:[^']|'')*'", "''");
                tc.verifyFalse(contains(outside, "DROP", IgnoreCase=true), sql);
            end
        end

        function defaultsPassValidationOnEveryRelease(tc)
            % No default value fails argument validation (R2024b validates
            % defaults eagerly).
            [db, ~] = ProtocolTests.recordingDb();
            calls = {
                @() db.getBreederPairs()
                @() db.getLitters()
                @() db.getProtocols()
                @() db.assignProtocol("S-1", "R-1")
                @() db.withdrawProtocolAssignment(42, "x")
                @() db.getProtocolAssignments()
                @() db.getProtocolUsage()};
            for i = 1:numel(calls)
                try
                    calls{i}();
                catch ME
                    isValidation = startsWith(string(ME.identifier), ...
                        ["MATLAB:validators:", "MATLAB:validation:"]) ...
                        || contains(ME.message, "default value");
                    tc.verifyFalse(isValidation, func2str(calls{i}) + ": " + ME.message);
                end
            end
        end
    end

    % =====================================================================
    % Against the scratch database
    % =====================================================================
    methods (Test, TestTags = {'Database'})
        function colonyRecordsAreRead(tc)
            % A pair, its litter and a protocol, written by a member in SQL,
            % read back by the getters; a birth names a litter that exists.
            fx = tc.requireDb();
            db = fx.Db;
            w = fx.makeWorld("colony", 0);
            q = @LabScratchDb.quote;
            dam = "BF-" + w.Key;
            sire = "BM-" + w.Key;
            pair = "P-" + w.Key;
            litter = "L-" + w.Key;
            code = "R-" + w.Key;
            db.addSubject(SubjectId=dam, ProjectId=w.ProjectId, SpeciesCode="meriones_unguiculatus", Sex="F");
            db.addSubject(SubjectId=sire, ProjectId=w.ProjectId, SpeciesCode="meriones_unguiculatus", Sex="M");
            db.runCommand("INSERT INTO lab.breeder_pair (pair_code, dam_subject_id, sire_subject_id) " + ...
                "VALUES (" + q(pair) + ", " + q(dam) + ", " + q(sire) + ")");
            db.runCommand("INSERT INTO lab.litter (litter_id, pair_code, litter_number, born_on, n_pups) " + ...
                "VALUES (" + q(litter) + ", " + q(pair) + ", 1, DATE '2025-05-01', 3)");
            db.runCommand("INSERT INTO lab.protocol (code, title, approved_on, expires_on) VALUES (" + ...
                q(code) + ", 'Test protocol', DATE '2019-06-26', DATE '2022-06-25')");

            tc.verifyEqual(LabScratchDb.column(db.getBreederPairs(SubjectId=sire), "pair_code"), pair);
            tc.verifyEqual(LabScratchDb.column(db.getBreederPairs(PairCode=pair), "dam_subject_id"), dam);
            L = db.getLitters(PairCode=pair);
            tc.verifyEqual(LabScratchDb.column(L, "litter_id"), litter);
            tc.verifyEqual(double(L.n_pups(1)), 3);
            tc.verifyEqual(string(fx.scalar("SELECT born_on::text AS v FROM lab.litter WHERE litter_id = " + ...
                q(litter))), "2025-05-01");
            P = db.getProtocols(Code=code);
            tc.assertEqual(height(P), 1);
            tc.verifyTrue(logical(P.is_expired(1)), "expired in 2022");

            t = datetime(2025, 5, 1, 12, 0, 0, "TimeZone", "America/New_York");
            eid = db.addBirthEvent(OccurredAt=t, SubjectId=w.SubjectId, LitterId=litter, ...
                DamSubjectId=dam, SireSubjectId=sire);
            tc.verifyEqual(LabScratchDb.column(db.getEventDetail(EventId=eid), "litter_id"), litter);
            err = tc.errorOf(@() db.addBirthEvent(OccurredAt=t, SubjectId=w.SubjectId, ...
                LitterId="NO-" + w.Key));
            tc.verifySubstring(string(err.message), "birth_event_litter_id_fkey");
            tc.verifyEqual(string(db.Connection.AutoCommit), "on");
        end

        function assignmentsAreALogWithWithdrawals(tc)
            % Assigned, moved, refused, withdrawn; the usage per species and
            % the integrity report follow.
            fx = tc.requireDb();
            db = fx.Db;
            w = fx.makeWorld("protocol", 0);
            q = @LabScratchDb.quote;
            old = "R-OLD-" + w.Key;
            new = "R-NEW-" + w.Key;
            db.runCommand("INSERT INTO lab.protocol (code, expires_on) VALUES (" + q(old) + ", " + ...
                "DATE '2022-06-25'), (" + q(new) + ", DATE '2099-06-25')");
            db.runCommand("INSERT INTO lab.protocol_species_limit (protocol_code, species_code, " + ...
                "approved_n, note) VALUES (" + q(new) + ", 'meriones_unguiculatus', 1, 'letter')");

            % The Master Log gives no date: none is stored, and the source is.
            first = db.assignProtocol(w.SubjectId, old, ...
                Attributes=struct("import", struct("source_value", old)));
            second = db.assignProtocol(w.SubjectId, new, AssignedOn=datetime(2025, 7, 1), Note="moved");
            tc.verifyClass(first, "double");
            tc.verifyGreaterThan(second, first);
            tc.verifyEqual(string(fx.scalar("SELECT coalesce(assigned_on::text, 'not recorded') || '|' " + ...
                "|| (attributes -> 'import' ->> 'source_value') AS v FROM lab.protocol_assignment " + ...
                "WHERE assignment_id = " + string(first))), "not recorded|" + old);
            tc.verifyEqual(string(fx.scalar("SELECT assigned_on::text || '|' || assigned_login || '|' " + ...
                "|| assigned_by AS v FROM lab.protocol_assignment WHERE assignment_id = " + ...
                string(second))), "2025-07-01|" + LabScratchDb.RwRole + "|" + fx.PersonId);

            T = db.getProtocolAssignments(SubjectId=w.SubjectId);
            tc.assertEqual(height(T), 1);
            tc.verifyEqual(double(T.assignment_id(1)), second);
            tc.verifyEqual(LabScratchDb.column(T, "protocol_code"), new);
            tc.verifyEqual(LabScratchDb.column(db.getProtocolAssignments(ProtocolCode=new), ...
                "subject_id"), w.SubjectId);
            H = db.getProtocolAssignments(SubjectId=w.SubjectId, CurrentOnly=false);
            tc.verifyEqual(double(H.assignment_id), [first; second]);
            tc.verifyEqual(logical(H.is_current), [false; true]);

            % What the database refuses reaches the caller with its message.
            err = tc.errorOf(@() db.assignProtocol(w.SubjectId, new));
            tc.verifySubstring(string(err.message), "is already on protocol");
            err = tc.errorOf(@() db.assignProtocol(w.SubjectId, old, AssignedOn=datetime(2025, 6, 30)));
            tc.verifySubstring(string(err.message), "which is earlier");
            err = tc.errorOf(@() db.assignProtocol(w.SubjectId, lower(new)));
            tc.verifySubstring(string(err.message), "is not registered");

            % Withdrawn: it stays, marked; the one before is current again.
            wid = db.withdrawProtocolAssignment(second, "entered for the wrong animal");
            tc.verifyEqual(double(db.getProtocolAssignments(SubjectId=w.SubjectId).assignment_id), first);
            H = db.getProtocolAssignments(SubjectId=w.SubjectId, CurrentOnly=false);
            tc.verifyEqual(logical(H.is_withdrawn), [false; true]);
            tc.verifyEqual(double(H.withdrawal_id(2)), wid);
            tc.verifyEqual(string(fx.scalar("SELECT reason || '|' || withdrawn_login AS v FROM " + ...
                "lab.protocol_assignment_withdrawal WHERE withdrawal_id = " + string(wid))), ...
                "entered for the wrong animal|" + LabScratchDb.RwRole);
            err = tc.errorOf(@() db.withdrawProtocolAssignment(second, "again"));
            tc.verifySubstring(string(err.message), "already withdrawn");

            U = db.getProtocolUsage(ProtocolCode=new);
            tc.assertEqual(height(U), 1);
            tc.verifyEqual([double(U.approved_n(1)), double(U.n_ever_assigned(1)), ...
                double(U.n_current_alive(1)), double(U.n_remaining(1))], [1 0 0 1], ...
                "the withdrawn assignment is not counted");
            U = db.getProtocolUsage(ProtocolCode=old);
            tc.verifyEqual([double(U.n_ever_assigned(1)), double(U.n_current_alive(1))], [1 1]);

            % Alive, on a protocol that has expired.
            R = fx.integrity(w.SubjectId, "subject_protocol_expired");
            tc.assertEqual(height(R), 1);
            tc.verifyEqual(LabScratchDb.column(R, "severity"), "error");
            tc.verifyEqual(string(db.Connection.AutoCommit), "on");
        end

        function aRenameCarriesTheProtocolLog(tc)
            % lab.fn_rename_subject (the administrator's) moves the subject's
            % assignments and withdrawals with it: the log is append-only,
            % and the rename is the one change it admits.
            fx = tc.requireDb();
            db = fx.Db;
            w = fx.makeWorld("protocol-rename", 0);
            q = @LabScratchDb.quote;
            code = "R-REN-" + w.Key;
            db.runCommand("INSERT INTO lab.protocol (code) VALUES (" + q(code) + ")");
            id = db.assignProtocol(w.SubjectId, code);
            db.withdrawProtocolAssignment(id, "entered twice");
            id2 = db.assignProtocol(w.SubjectId, code);
            old = w.SubjectId;
            new = old + "-renamed";
            fx.Admin.runQuery("SELECT 1 AS ok FROM lab.fn_rename_subject(" + q(old) + ", " + q(new) + ")");
            H = db.getProtocolAssignments(SubjectId=new, CurrentOnly=false);
            tc.verifyEqual(double(H.assignment_id), [id; id2], "the same rows, relabelled");
            tc.verifyEqual(logical(H.is_withdrawn), [true; false]);
            tc.verifyEqual(height(db.getProtocolAssignments(SubjectId=old, CurrentOnly=false)), 0);
            tc.verifyEqual(double(db.getProtocolAssignments(SubjectId=new).assignment_id), id2);
        end
    end

    % =====================================================================
    % Helpers
    % =====================================================================
    methods (Access = private)
        function fx = requireDb(tc)
            tc.assumeTrue(tc.Fx.Available, tc.Fx.Reason);
            fx = tc.Fx;
        end

        function err = errorOf(tc, fn)
            %ERROROF The MException FN throws; a verification failure if none.
            err = [];
            try
                fn();
            catch err
            end
            if isempty(err)
                tc.verifyFail("expected an error from " + func2str(fn) + ", but it succeeded");
                err = MException("ProtocolTests:noError", "(no error)");
            end
        end
    end

    methods (Static, Access = private)
        function [db, conn] = recordingDb()
            conn = RecordingConnection();
            db = CarasLabDB(Connection=conn, PersonId="00000000-0000-0000-0000-000000000001");
            conn.clearLog();
        end
    end
end
