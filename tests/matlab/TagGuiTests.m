classdef (SharedTestFixtures = {LabScratchDb}) TagGuiTests < matlab.uitest.TestCase
%TAGGUITESTS Tests of the Tags filter and the tag editor of CarasLabDBApp.
%
%   The class also holds the app's other GUI tests that share this fixture:
%   the browse filters and columns, the toolbar and shortcut list, the typed
%   number rule (CarasLabDBApp.parseNumber) and typed time of day
%   (CarasLabDBApp.wallClockTime), the variables editor, the file-disposition
%   dialog, the integrity report's file actions with the find-missing-files
%   dialog, the file-location window (Locate file…, Ctrl+O),
%   the scan directories dialog (Ctrl+Shift+D) and the project editor.
%
%   results = runtests("tests/matlab/TagGuiTests.m")
%
%   Needs the scratch database of LABSCRATCHDB (see its help) and a display:
%   the app's windows open on screen while the tests drive them with
%   matlab.uitest gestures (type, press, choose).
%
%   How the modal tag editor is driven: it blocks in uiwait, so each test
%   opens it from the test (Ctrl+T, the toolbar button, or showTagEditor)
%   while a timer finds the window, runs the test's steps against it and
%   closes it; what the steps observe is checked once the editor returns.
%   Inside a timer callback matlab.uitest does not wait for the app to
%   handle a gesture, so those steps use typeIn / pressOn / chooseIn /
%   dismissAlert, which do the gesture and then wait until the control's
%   callback has returned and the control shows what was typed or chosen.
%
%   Keyboard shortcuts: matlab.uitest has no key-press gesture, so a
%   shortcut is tested by calling the window's KeyPressFcn with the event
%   a uifigure would deliver (Key, Modifier, Character). That tests the
%   dispatch; whether the real window delivers the key -- for example while
%   a text box has focus -- is a check for a person at the keyboard.
%
%   Alerts: the folder alertSpy is put on the path, where its uialert
%   records each alert's text and then shows the real alert, which the tests
%   dismiss with dismissAlertDialog (proving that it appeared). Its
%   uiconfirm records each confirmation and, while the groot appdata
%   "TagGuiTests_confirmAnswer" holds an option, answers with it instead of
%   showing the dialog (a uiconfirm cannot be answered from the timer that
%   drives a modal window); otherwise the real dialog is shown. Two hooks
%   let a test act at a moment it could not otherwise reach: the function in
%   "TagGuiTests_confirmHook" is called while a confirmation is "on the
%   screen", before it is answered, and the folder's uiprogressdlg calls the
%   one in "TagGuiTests_progressHook" each time the app asks whether Stop
%   was pressed, which it does in the middle of reading a file.
%
%   The user's own CarasLabDBApp preferences are saved before the tests and
%   restored afterwards; the tests start from the defaults.
%
%   See also LABSCRATCHDB, TAGTESTS, CARASLABDBAPP.

    properties
        Fx      % the LabScratchDb shared fixture
        App     % the CarasLabDBApp under test
    end

    properties (Constant)
        TimeLimit = 150     % seconds one test may run before its windows are closed
        GestureLimit = 20   % seconds the app may take to handle one gesture
    end

    methods (TestClassSetup)
        function setupClass(tc)
            import matlab.unittest.fixtures.PathFixture
            import matlab.unittest.fixtures.SuppressedWarningsFixture
            tc.Fx = tc.getSharedTestFixtures("LabScratchDb");

            had = ispref("CarasLabDBApp", "Prefs");
            saved = [];
            if had
                saved = getpref("CarasLabDBApp", "Prefs");
                rmpref("CarasLabDBApp", "Prefs");
            end
            tc.addTeardown(@() TagGuiTests.restorePrefs(had, saved));

            setappdata(groot, "TagGuiTests_realUialert", @uialert);
            setappdata(groot, "TagGuiTests_realUiconfirm", @uiconfirm);
            setappdata(groot, "TagGuiTests_realUiprogressdlg", @uiprogressdlg);
            tc.applyFixture(PathFixture(fullfile(fileparts(mfilename("fullpath")), "alertSpy")));
            tc.addTeardown(@() rmappdata(groot, "TagGuiTests_realUialert"));
            tc.addTeardown(@() rmappdata(groot, "TagGuiTests_realUiconfirm"));
            tc.addTeardown(@() rmappdata(groot, "TagGuiTests_realUiprogressdlg"));
            tc.applyFixture(SuppressedWarningsFixture("MATLAB:uiautomation:Driver:WarnInHGCallbacks"));
        end
    end

    methods (TestMethodSetup)
        function openApp(tc)
            tc.assumeTrue(tc.Fx.Available, tc.Fx.Reason);
            % Closing the previous test's app saved its filter and tab; start
            % every test from the defaults instead.
            if ispref("CarasLabDBApp", "Prefs")
                rmpref("CarasLabDBApp", "Prefs");
            end
            setappdata(groot, "TagGuiTests_alerts", []);
            setappdata(groot, "TagGuiTests_confirms", []);
            setappdata(groot, "TagGuiTests_confirmAnswer", []);
            setappdata(groot, "TagGuiTests_confirmHook", []);
            setappdata(groot, "TagGuiTests_progressHook", []);
            % A window that nothing answers (a modal dialog the test did not
            % expect) would otherwise block the whole run.
            watchdog = timer("StartDelay", TagGuiTests.TimeLimit, ...
                "TimerFcn", @(~, ~) TagGuiTests.closeEverything());
            start(watchdog);
            tc.addTeardown(@() tc.endWatchdog(watchdog));
            tc.App = CarasLabDBApp(tc.Fx.Db);
            tc.addTeardown(@() tc.closeAll());
        end
    end

    % =====================================================================
    % Tags filter field
    % =====================================================================
    methods (Test)
        function tagFilterMatchesDatabase(tc)
            % Section 9: the Tags field on each browse tab gives the rows
            % lab.fn_find_by_tags gives (as in section 4).
            w = tc.guiWorld();
            m = tc.mainParts();
            tc.chooseTab("artifacts");
            cases = {
                "stage:raw",            "stage:raw", "", ""
                "stage:raw -qc:fail",   "stage:raw", "", "qc:fail"
                "qc:*",                 "qc:*",      "", ""
                "-qc:*",                strings(1, 0), "", "qc:*"
                "gui_bare",             "gui_bare",  "", ""
                "  Stage:RAW   Topic:Gui ", ["stage:raw", "topic:gui"], "", ""};
            for i = 1:size(cases, 1)
                tc.type(m.TagField, cases{i, 1});
                tc.verifyEmpty(TagGuiTests.alerts(), "no alert for '" + cases{i, 1} + "'");
                got = LabScratchDb.column(m.Tables.artifacts.Data, "artifact_id");
                want = tc.Fx.findByTagsSql("artifact", cases{i, 2}, [], ...
                    TagGuiTests.nonEmpty(cases{i, 4}), true);
                tc.verifyEqual(sort(got), sort(want), "artifacts: '" + cases{i, 1} + "'");
                tc.verifySubstring(string(m.Status.Text), "tags: " + strtrim(cases{i, 1}));
            end
            tc.verifyTrue(ismember(w.A(1), LabScratchDb.column(m.Tables.artifacts.Data, "artifact_id")), ...
                "the last case (stage:raw topic:gui) includes this test's first artifact");

            tc.type(m.TagField, "cohort:a");
            tc.chooseTab("subjects");
            tc.verifyEqual(sort(LabScratchDb.column(m.Tables.subjects.Data, "subject_id")), ...
                sort(tc.Fx.findByTagsSql("subject", "cohort:a")));
            tc.type(m.TagField, "qc:pass");
            tc.chooseTab("events");
            tc.verifyEqual(sort(LabScratchDb.column(m.Tables.events.Data, "event_id")), ...
                sort(tc.Fx.findByTagsSql("event", "qc:pass")));
            tc.chooseTab("sessions");
            tc.type(m.TagField, "-qc:*");
            tc.verifyEqual(sort(LabScratchDb.column(m.Tables.sessions.Data, "session_id")), ...
                sort(tc.Fx.findByTagsSql("session", [], [], "qc:*")));
        end

        function malformedTokenShowsAMessage(tc)
            % Section 9: a malformed token gives an alert and a status line,
            % not a stack trace, and the app stays usable.
            m = tc.mainParts();
            tc.chooseTab("artifacts");
            tc.type(m.TagField, "stage:raw!");
            a = TagGuiTests.alerts();
            tc.assertNumElements(a, 1);
            tc.verifyEqual(a.Title, "Invalid filter");
            tc.verifySubstring(a.Message, "Invalid tag 'stage:raw!'");
            tc.verifySubstring(string(m.Status.Text), "Filter error: Invalid tag 'stage:raw!'");
            tc.dismissAlertDialog(m.Fig);
            tc.type(m.TagField, "-");
            tc.type(m.TagField, "stage:raw");
            tc.verifyNumElements(TagGuiTests.alerts(), 1, "no further alerts");
            tc.verifyEqual(sort(LabScratchDb.column(m.Tables.artifacts.Data, "artifact_id")), ...
                sort(tc.Fx.findByTagsSql("artifact", "stage:raw")));
        end

        function unknownTagInTheFilterIsReported(tc)
            % A tag that is not registered is refused with the database's
            % explanation and the table is left as it was: lab.fn_tag_match
            % would treat the typo in "-qc:fial" as "excludes nothing". A
            % tag whose namespace does not apply to the tab's rows is not a
            % typo (the Tags field is shared by all tabs): no alert, and the
            % status line says why it cannot match here.
            tc.guiWorld();
            m = tc.mainParts();
            tc.chooseTab("artifacts");
            tc.type(m.TagField, "stage:raw");
            before = LabScratchDb.column(m.Tables.artifacts.Data, "artifact_id");
            tc.assertEmpty(TagGuiTests.alerts());

            tc.type(m.TagField, "stage:raw -qc:fial");
            a = TagGuiTests.alerts();
            tc.assertNumElements(a, 1);
            tc.verifyEqual(a.Title, "Invalid filter");
            tc.verifySubstring(a.Message, "qc:fial");
            tc.verifySubstring(a.Message, "is not registered");
            tc.verifySubstring(string(m.Status.Text), "Filter error:");
            tc.verifyEqual(LabScratchDb.column(m.Tables.artifacts.Data, "artifact_id"), before, ...
                "the table is left as it was");
            tc.dismissAlertDialog(m.Fig);

            setappdata(groot, "TagGuiTests_alerts", []);
            tc.type(m.TagField, "cohort:a");
            tc.verifyEmpty(TagGuiTests.alerts(), "a tag for another kind of row is not an error");
            tc.verifySubstring(string(m.Status.Text), "tags of namespace cohort apply to");
        end

        function clearEmptiesTheTagsField(tc)
            % Section 9: Clear (and Esc) empty the Tags field and unfilter.
            m = tc.mainParts();
            tc.chooseTab("artifacts");
            allIds = sort(LabScratchDb.column(m.Tables.artifacts.Data, "artifact_id"));
            tc.type(m.TagField, "qc:*");
            tc.press(m.Clear);
            tc.verifyEqual(string(m.TagField.Value), "");
            tc.verifyEqual(sort(LabScratchDb.column(m.Tables.artifacts.Data, "artifact_id")), allIds);
            tc.type(m.TagField, "qc:*");
            TagGuiTests.key(m.Fig, "escape", {});
            tc.verifyEqual(string(m.TagField.Value), "", "Esc clears too");
        end

        function tagFilterIsRememberedOnReopen(tc)
            % Section 9: the LastTagFilter pref is restored after close and reopen.
            m = tc.mainParts();
            tc.chooseTab("artifacts");
            tc.type(m.TagField, "stage:raw -qc:fail");
            close(m.Fig);                       % CloseRequestFcn -> delete -> savePrefs
            tc.verifyFalse(isvalid(tc.App));
            p = getpref("CarasLabDBApp", "Prefs");
            tc.verifyEqual(p.LastTagFilter, "stage:raw -qc:fail");

            tc.App = CarasLabDBApp(tc.Fx.Db);
            m = tc.mainParts();
            tc.verifyEqual(string(m.TagField.Value), "stage:raw -qc:fail");
            tc.verifyEqual(string(findall(tc.App.Fig, "Type", "uitabgroup").SelectedTab.Tag), ...
                "artifacts", "the last tab is restored too");
            tc.verifyEqual(sort(LabScratchDb.column(m.Tables.artifacts.Data, "artifact_id")), ...
                sort(tc.Fx.findByTagsSql("artifact", "stage:raw", [], "qc:fail")), ...
                "the remembered filter is applied on opening");
        end
    end

    % =====================================================================
    % Tag editor
    % =====================================================================
    methods (Test)
        function ctrlTOpensEditorForSelectedRow(tc)
            % Section 9: Ctrl+T on a selected row; the editor's lists.
            w = tc.guiWorld();
            db = tc.Fx.Db;
            aid = w.A(1);
            tc.selectRow("artifacts", aid);
            obs = tc.withEditor(@() TagGuiTests.key(tc.App.Fig, "t", {'control'}, char(20)), ...
                @(ed, obs) local_inspect(tc, ed, obs));

            tc.verifySubstring(obs("name"), "artifact " + aid);
            want = CarasLabDB.displayTag(tc.currentTags("artifact", aid));
            tc.verifyEqual(sort(obs("listed")), sort(want), "lists the current tags");
            NS = db.getTagNamespaces(AppliesTo="artifact");
            tc.verifyEqual(sort(obs("namespaces")), sort(string(NS.namespace)), ...
                "only namespaces whose applies_to includes artifact");
            tc.verifyEqual(obs("lastNamespace"), "tag", "bare tags last");
            tc.verifyTrue(obs("valueEditable"));
            tc.verifyEqual(obs("stageValues"), string(db.getTags(Namespace="stage").value), ...
                "value list = getTags of the namespace");
            tc.verifySubstring(obs("stageHint"), "stage: mutable · single-valued · closed vocabulary");
            tc.verifyTrue(obs("setEnabledForStage"));
            tc.verifyFalse(obs("setEnabledForTopic"));
            tc.verifyTrue(obs("escResumed"), "Esc closes the editor");

            function local_inspect(tc, ed, obs)
                obs("name") = string(ed.Fig.Name);
                obs("listed") = TagGuiTests.listed(ed);
                obs("namespaces") = reshape(string(ed.Ns.ItemsData), [], 1);
                obs("lastNamespace") = string(ed.Ns.ItemsData{end});
                obs("valueEditable") = logical(ed.Value.Editable);
                tc.chooseIn(ed.Ns, "stage");
                obs("stageValues") = reshape(string(ed.Value.Items), [], 1);
                obs("stageHint") = string(ed.Hint.Text);
                obs("setEnabledForStage") = logical(ed.Set.Enable);
                tc.chooseIn(ed.Ns, "topic");
                obs("setEnabledForTopic") = logical(ed.Set.Enable);
                TagGuiTests.key(ed.Fig, "escape", {});
                obs("escResumed") = TagGuiTests.resumed(ed.Fig);
            end
        end

        function addSetAndRemoveWork(tc)
            % Section 9: Add, Set and Remove through the buttons; bare tags.
            db = tc.Fx.Db;
            w = tc.Fx.makeWorld("gui-edit", 1);
            aid = w.ArtifactIds(1);
            tc.chooseTab("artifacts");
            tc.selectRow("artifacts", aid);
            obs = tc.withEditor(@() tc.press(tc.mainParts().TagsBtn), @(ed, obs) local_edit(tc, ed, obs));

            tc.verifyEqual(obs("afterAdd"), "topic:gui_add");
            tc.verifyEqual(obs("statusAdd"), "Added topic:gui_add.");
            tc.verifyEqual(obs("afterSet1"), ["stage:raw"; "topic:gui_add"]);
            tc.verifyEqual(obs("afterSet2"), ["stage:sorted"; "topic:gui_add"]);
            tc.verifyEqual(obs("statusSetAgain"), "stage:sorted was already set.");
            tc.verifyEqual(obs("rowsAfterSetAgain"), obs("rowsAfterSet2"), "Set of the current value writes nothing");
            tc.verifyEqual(obs("afterRemove"), "stage:sorted");
            tc.verifyEqual(obs("afterBare"), ["stage:sorted"; "tag:gui_bare2"]);
            tc.verifyTrue(ismember("gui_bare2", obs("listedBare")), "a bare tag is listed bare");
            tc.verifyEmpty(TagGuiTests.alerts());
            H = db.getEntityTags("artifact", aid, History=true);
            tc.verifyEqual(string(H.op)', ["add", "add", "remove", "add", "remove", "add"]);

            function local_edit(tc, ed, obs)
                cur = @() tc.currentTags("artifact", aid);
                tc.typeIn(ed.Value, "topic:gui_add");
                tc.pressOn(ed.Add);
                obs("afterAdd") = cur();
                obs("statusAdd") = string(ed.Status.Text);
                tc.chooseIn(ed.Ns, "stage");
                tc.chooseIn(ed.Value, "raw");
                tc.pressOn(ed.Set);
                obs("afterSet1") = cur();
                tc.chooseIn(ed.Ns, "stage");
                tc.chooseIn(ed.Value, "sorted");
                tc.pressOn(ed.Set);
                obs("afterSet2") = cur();
                obs("rowsAfterSet2") = height(db.getEntityTags("artifact", aid, History=true));
                tc.chooseIn(ed.Ns, "stage");
                tc.chooseIn(ed.Value, "sorted");
                tc.pressOn(ed.Set);
                obs("statusSetAgain") = string(ed.Status.Text);
                obs("rowsAfterSetAgain") = height(db.getEntityTags("artifact", aid, History=true));
                tc.chooseIn(ed.Table, [find(TagGuiTests.listed(ed) == "topic:gui_add"), 1]);
                tc.pressOn(ed.Remove);
                obs("afterRemove") = cur();
                tc.chooseIn(ed.Ns, "tag (bare)");
                tc.typeIn(ed.Value, "gui_bare2");
                tc.pressOn(ed.Add);
                obs("afterBare") = cur();
                obs("listedBare") = TagGuiTests.listed(ed);
                tc.pressOn(ed.Close);
            end
        end

        function typingAValueNeverWrites(tc)
            % Section 9: typing in the Value box writes nothing, whatever is
            % clicked next; Enter selects the namespace and the button.
            db = tc.Fx.Db;
            w = tc.Fx.makeWorld("gui-typing", 1);
            aid = w.ArtifactIds(1);
            db.addTag("artifact", aid, "topic:keep");
            H0 = db.getEntityTags("artifact", aid, History=true);
            obs = tc.withEditor(@() tc.App.showTagEditor("artifact", aid), @(ed, obs) local_type(tc, ed, obs));

            tc.verifyEqual(obs("nsAfterTopic"), "topic");
            tc.verifyEqual(obs("statusTopic"), "Press Add (Enter or Space) to apply topic:typed_only.");
            tc.verifyEqual(obs("nsAfterStage"), "stage");
            tc.verifyEqual(obs("statusStage"), "Press Set (Enter or Space) to apply stage:raw.");
            tc.verifyEqual(obs("valueKept"), "stage:raw", "the typed text stays in the box");
            tc.verifyEqual(obs("rowsAfterTyping"), height(H0));
            tc.verifyEqual(obs("rowsAfterList"), height(H0), "type, then click the list");
            tc.verifyEqual(obs("rowsAfterRemove"), height(H0), "type, then Remove (nothing selected)");
            tc.verifySubstring(obs("removeAlert"), "does not currently have tag stage:sorted");
            H1 = db.getEntityTags("artifact", aid, History=true);
            tc.verifyEqual(H1.assignment_id, H0.assignment_id, "type, then Close: nothing written");

            function local_type(tc, ed, obs)
                rows = @() height(db.getEntityTags("artifact", aid, History=true));
                tc.typeIn(ed.Value, "topic:typed_only");
                obs("nsAfterTopic") = string(ed.Ns.Value);
                obs("statusTopic") = string(ed.Status.Text);
                tc.typeIn(ed.Value, "stage:raw");
                obs("nsAfterStage") = string(ed.Ns.Value);
                obs("statusStage") = string(ed.Status.Text);
                obs("valueKept") = string(ed.Value.Value);
                obs("rowsAfterTyping") = rows();
                % type, then Remove with nothing selected in the list (the
                % typed tag is registered but not on this artifact)
                tc.typeIn(ed.Value, "stage:sorted");
                setappdata(groot, "TagGuiTests_alerts", []);
                tc.pressOn(ed.Remove);
                a = TagGuiTests.alerts();
                obs("removeAlert") = strjoin([a.Message], newline);
                tc.dismissAlert(ed.Fig);
                obs("rowsAfterRemove") = rows();
                % type, then click the list
                tc.typeIn(ed.Value, "topic:typed_2");
                tc.chooseIn(ed.Table, [1 1]);
                obs("rowsAfterList") = rows();
                % type, then Close
                tc.typeIn(ed.Value, "topic:typed_4");
                tc.pressOn(ed.Close);
            end
        end

        function removeWithoutSelectionUsesTheTypedTag(tc)
            % Section 9 (observation): with no row selected, Remove removes
            % the tag in the Value box. That is a write, so it is reported.
            db = tc.Fx.Db;
            w = tc.Fx.makeWorld("gui-rmtyped", 1);
            aid = w.ArtifactIds(1);
            db.addTag("artifact", aid, ["topic:keep", "topic:other"]);
            obs = tc.withEditor(@() tc.App.showTagEditor("artifact", aid), @(ed, obs) local_rm(tc, ed, obs));
            tc.verifyEmpty(obs("selection"), "nothing was selected in the list");
            tc.log(1, "Remove with no list selection removed the typed tag: now " + ...
                strjoin(tc.currentTags("artifact", aid), ", "));
            tc.verifyEqual(tc.currentTags("artifact", aid), "topic:other");

            function local_rm(tc, ed, obs)
                tc.typeIn(ed.Value, "topic:keep");
                obs("selection") = ed.Table.Selection;
                tc.pressOn(ed.Remove);
                tc.pressOn(ed.Close);
            end
        end

        function deleteKeyNeverRemovesTheTypedTag(tc)
            % The Delete key acts only on a tag selected in the list: a tag
            % typed in the Value box (then Enter, focus on a button) is not
            % removed by it, and nothing is written. The Remove button keeps
            % its behaviour (removeWithoutSelectionUsesTheTypedTag).
            db = tc.Fx.Db;
            w = tc.Fx.makeWorld("gui-delkey", 1);
            aid = w.ArtifactIds(1);
            db.addTag("artifact", aid, ["topic:keep", "topic:other"]);
            before = tc.currentTags("artifact", aid);
            obs = tc.withEditor(@() tc.App.showTagEditor("artifact", aid), @(ed, obs) local_del(tc, ed, obs));
            tc.verifyEmpty(obs("selection"), "nothing was selected in the list");
            tc.verifyEqual(tc.currentTags("artifact", aid), before, "the typed tag was not removed");

            function local_del(tc, ed, obs)
                tc.typeIn(ed.Value, "topic:keep");
                obs("selection") = ed.Table.Selection;
                setappdata(groot, "TagGuiTests_alerts", []);
                TagGuiTests.key(ed.Fig, "delete", {});
                tc.dismissAlert(ed.Fig);
                tc.pressOn(ed.Close);
            end
        end

        function editorKeyboardShortcuts(tc)
            % Section 9: Ctrl+Enter, Ctrl+S, Delete, Ctrl+R, Ctrl+?, Esc.
            db = tc.Fx.Db;
            w = tc.Fx.makeWorld("gui-keys", 1);
            aid = w.ArtifactIds(1);
            obs = tc.withEditor(@() tc.App.showTagEditor("artifact", aid), @(ed, obs) local_keys(tc, ed, obs));

            tc.verifyEqual(obs("ctrlEnter"), "topic:k1");
            tc.verifyEqual(obs("ctrlS"), ["stage:raw"; "topic:k1"]);
            tc.verifyEqual(obs("ctrlSMulti"), obs("ctrlS"), "Ctrl+S does nothing for a multi-valued namespace");
            tc.verifyEqual(obs("delete"), "stage:raw");
            tc.verifyFalse(ismember("topic:behind_its_back", obs("listedBeforeReload")));
            tc.verifyTrue(ismember("topic:behind_its_back", obs("listedAfterReload")), "Ctrl+R reloads");
            for s = ["Ctrl+Enter", "Ctrl+S", "Delete", "Ctrl+R", "Esc", "Ctrl+?"]
                tc.verifySubstring(obs("help"), s);
            end
            tc.verifyTrue(obs("escResumed"), "Esc closes the editor");

            function local_keys(tc, ed, obs)
                cur = @() tc.currentTags("artifact", aid);
                ctrl = {'control'};
                tc.typeIn(ed.Value, "topic:k1");
                TagGuiTests.key(ed.Fig, "return", ctrl);
                obs("ctrlEnter") = cur();
                tc.chooseIn(ed.Ns, "stage");
                tc.chooseIn(ed.Value, "raw");
                TagGuiTests.key(ed.Fig, "s", ctrl, char(19));
                obs("ctrlS") = cur();
                tc.chooseIn(ed.Ns, "topic");
                tc.typeIn(ed.Value, "k2");
                TagGuiTests.key(ed.Fig, "s", ctrl, char(19));
                obs("ctrlSMulti") = cur();
                tc.chooseIn(ed.Table, [find(TagGuiTests.listed(ed) == "topic:k1"), 1]);
                TagGuiTests.key(ed.Fig, "delete", {});
                obs("delete") = cur();
                db.addTag("artifact", aid, "topic:behind_its_back");
                obs("listedBeforeReload") = TagGuiTests.listed(ed);
                TagGuiTests.key(ed.Fig, "r", ctrl, char(18));
                obs("listedAfterReload") = TagGuiTests.listed(ed);
                setappdata(groot, "TagGuiTests_alerts", []);
                TagGuiTests.key(ed.Fig, "slash", ctrl, '?');
                a = TagGuiTests.alerts();
                obs("help") = strjoin([a.Message], newline);
                tc.dismissAlert(ed.Fig);
                TagGuiTests.key(ed.Fig, "escape", {});
                obs("escResumed") = TagGuiTests.resumed(ed.Fig);
            end
        end

        function policyErrorsAreAlerts(tc)
            % Section 9: immutable remove, closed vocabulary and applies_to
            % refusals appear as alerts and the editor stays usable.
            db = tc.Fx.Db;
            w = tc.Fx.makeWorld("gui-policy", 1);
            db.setTag("subject", w.SubjectId, "cohort:a");

            obs = tc.withEditor(@() tc.App.showTagEditor("subject", w.SubjectId), ...
                @(ed, obs) local_immutable(tc, ed, obs));
            tc.verifyEqual(obs("title"), "Tag not applied");
            tc.verifySubstring(obs("message"), "tag namespace cohort is immutable");
            tc.verifyEqual(tc.currentTags("subject", w.SubjectId), ["cohort:a"; "topic:still_usable"]);

            obs = tc.withEditor(@() tc.App.showTagEditor("artifact", w.ArtifactIds(1)), ...
                @(ed, obs) local_closed(tc, ed, obs));
            tc.verifySubstring(obs("message"), "closed vocabulary");
            tc.verifyEqual(tc.currentTags("artifact", w.ArtifactIds(1)), "stage:raw");

            obs = tc.withEditor(@() tc.App.showTagEditor("event", w.EventId), ...
                @(ed, obs) local_applies(tc, ed, obs));
            tc.verifySubstring(obs("message"), "tags of namespace stage apply to artifact only, not to event");
            tc.verifyEqual(tc.currentTags("event", w.EventId), "qc:pass");

            function local_immutable(tc, ed, obs)
                tc.chooseIn(ed.Table, [find(TagGuiTests.listed(ed) == "cohort:a"), 1]);
                tc.pressOn(ed.Remove);
                local_alert(tc, ed, obs);
                tc.chooseIn(ed.Ns, "topic");
                tc.typeIn(ed.Value, "still_usable");
                tc.pressOn(ed.Add);
                tc.pressOn(ed.Close);
            end
            function local_closed(tc, ed, obs)
                tc.typeIn(ed.Value, "stage:not_a_stage");
                tc.pressOn(ed.Set);
                local_alert(tc, ed, obs);
                tc.chooseIn(ed.Ns, "stage");
                tc.chooseIn(ed.Value, "raw");
                tc.pressOn(ed.Set);
                tc.pressOn(ed.Close);
            end
            function local_applies(tc, ed, obs)
                tc.typeIn(ed.Value, "stage:raw");
                tc.pressOn(ed.Add);
                local_alert(tc, ed, obs);
                tc.chooseIn(ed.Ns, "qc");
                tc.chooseIn(ed.Value, "pass");
                tc.pressOn(ed.Set);
                tc.pressOn(ed.Close);
            end
            function local_alert(tc, ed, obs)
                a = TagGuiTests.alerts();
                tc.assertNotEmpty(a, "no alert was shown");
                obs("title") = a(end).Title;
                obs("message") = a(end).Message;
                tc.dismissAlert(ed.Fig);       % fails if no real alert is open
                setappdata(groot, "TagGuiTests_alerts", []);
            end
        end
    end

    % =====================================================================
    % Toolbar, help, refresh
    % =====================================================================
    methods (Test)
        function toolbarButtonOpensTheSameEditor(tc)
            % Section 9: the Tags… button opens the editor for the selected row.
            w = tc.Fx.makeWorld("gui-toolbar", 0);
            tc.chooseTab("events");
            tc.selectRow("events", w.EventId);
            obs = tc.withEditor(@() tc.press(tc.mainParts().TagsBtn), @(ed, obs) local_name(ed, obs));
            tc.verifyEqual(obs("name"), "Tags · event " + w.EventId);
            tc.verifyEqual(sort(obs("namespaces")), ...
                sort(string(tc.Fx.Db.getTagNamespaces(AppliesTo="event").namespace)));

            function local_name(ed, obs)
                obs("name") = string(ed.Fig.Name);
                obs("namespaces") = reshape(string(ed.Ns.ItemsData), [], 1);
                uiresume(ed.Fig);
            end
        end

        function noSelectionGivesAMessage(tc)
            % Section 9: with no row selected the editor does not open; a
            % message says why. Ctrl+T on the Custom SQL tab likewise.
            m = tc.mainParts();
            tc.chooseTab("artifacts");
            m.Tables.artifacts.Selection = [];
            tc.press(m.TagsBtn);
            tc.dismissAlertDialog(m.Fig);
            TagGuiTests.key(m.Fig, "t", {'control'}, char(20));
            tc.dismissAlertDialog(m.Fig);
            a = TagGuiTests.alerts();
            tc.assertNumElements(a, 2);
            tc.verifyEqual([a.Title], ["Tags", "Tags"]);
            tc.verifyEqual([a.Message], ["Select a row first.", "Select a row first."]);
            tc.verifyEmpty(TagGuiTests.findEditor());
            setappdata(groot, "TagGuiTests_alerts", []);
            tc.chooseTab("sql");
            TagGuiTests.key(m.Fig, "t", {'control'}, char(20));
            a = TagGuiTests.alerts();
            tc.assertNumElements(a, 1);
            tc.verifyEqual(a.Message, "Tags are edited on the browse tabs.");
            tc.dismissAlertDialog(m.Fig);
        end

        function shortcutHelpListsCtrlT(tc)
            % Section 9: Ctrl+? lists Ctrl+T; no other main-window shortcut
            % takes Ctrl+T, and Ctrl+Shift+T reaches the same action.
            m = tc.mainParts();
            TagGuiTests.key(m.Fig, "slash", {'control'}, '?');
            a = TagGuiTests.alerts();
            tc.assertNumElements(a, 1);
            tc.verifyEqual(a.Title, "Keyboard shortcuts");
            tc.verifySubstring(a.Message, "Ctrl+T           Tags of the selected row");
            lines = splitlines(a.Message);
            tc.verifyEqual(nnz(contains(lines, "Ctrl+T")), 1, "Ctrl+T is listed once");
            tc.dismissAlertDialog(m.Fig);
            setappdata(groot, "TagGuiTests_alerts", []);
            tc.chooseTab("artifacts");
            m.Tables.artifacts.Selection = [];
            TagGuiTests.key(m.Fig, "t", {'control', 'shift'}, char(20));
            a = TagGuiTests.alerts();
            tc.assertNumElements(a, 1);
            tc.verifyEqual(a.Message, "Select a row first.", "Ctrl+Shift+T goes to the tag action");
            tc.dismissAlertDialog(m.Fig);
        end

        function newActionsAreOnTheToolbarAndInTheShortcutList(tc)
            % Variables, Retract, Husbandry and Integrity each have a toolbar
            % button, and Ctrl+? lists their shortcuts.
            m = tc.mainParts();
            for txt = ["Variables…", "Retract…", "File…", "Locate file…", "Husbandry…", "Integrity…", "Add Project"]
                tc.verifyNumElements(findall(m.Fig, "Type", "uibutton", "Text", txt), 1, txt);
            end
            TagGuiTests.key(m.Fig, "slash", {'control'}, '?');
            a = TagGuiTests.alerts();
            tc.assertNumElements(a, 1);
            for shortcut = ["Ctrl+L ", "Ctrl+Delete ", "Ctrl+Shift+F ", "Ctrl+O ", "Ctrl+H ", "Ctrl+I ", "Ctrl+D ", "Ctrl+E ", "Ctrl+Shift+P "]
                tc.verifySubstring(a.Message, shortcut);
            end
            tc.dismissAlertDialog(m.Fig);
        end

        function fileDispositionNeedsASelectedArtifact(tc)
            % Ctrl+Shift+F (what became of a file) acts on a selected
            % artifact only; without one, or on another tab, a message says so.
            m = tc.mainParts();
            tc.chooseTab("artifacts");
            m.Tables.artifacts.Selection = [];
            TagGuiTests.key(m.Fig, "f", {'control', 'shift'}, char(6));
            a = TagGuiTests.alerts();
            tc.assertNumElements(a, 1);
            tc.verifyEqual(a.Title, "File disposition");
            tc.verifyEqual(a.Message, "Select a row first.");
            tc.dismissAlertDialog(m.Fig);
            setappdata(groot, "TagGuiTests_alerts", []);
            tc.chooseTab("events");
            TagGuiTests.key(m.Fig, "f", {'control', 'shift'}, char(6));
            a = TagGuiTests.alerts();
            tc.assertNumElements(a, 1);
            tc.verifySubstring(a.Message, "Artifacts tab");
            tc.dismissAlertDialog(m.Fig);
        end

        function fileDispositionSaveRecordsItAndSaysSo(tc)
            % Save in the file-disposition dialog writes one disposition, at
            % the day picked and the time typed as a clock in this
            % computer's zone shows them; the dialog returns true, and once
            % its window is gone the main window says what was recorded
            % (on the Custom SQL tab, which nothing re-reads) or reads its
            % browse tab again. A file recorded as deleted can only be
            % restored.
            db = tc.Fx.Db;
            fx = tc.Fx;
            m = tc.mainParts();
            w = fx.makeWorld("gui-disp", 1);
            aid = w.ArtifactIds(1);

            tc.chooseTab("sql");
            obs = tc.withWindow("File disposition", ...
                @() setappdata(groot, "TagGuiTests_saved", tc.App.showFileDispositionDialog(aid)), ...
                @(f, obs) local_steps(f, obs, "deleted", "14:05"));
            tc.verifyEqual(obs("choices"), ["deleted"; "moved"; "replaced"], "a present file");
            tc.verifyTrue(getappdata(groot, "TagGuiTests_saved"), "Save wrote a disposition");
            tc.verifyEqual(string(m.Status.Text), "Recorded the file of artifact " + aid + ...
                " as deleted (its row stays active)");
            L = db.getArtifactDispositions(ArtifactId=aid);
            tc.assertEqual(height(L), 1);
            tc.verifyEqual(string(L.disposition(1)), "deleted");
            % 2026-11-01: the clocks went back that morning in North America.
            tc.verifyEqual(string(fx.scalar("SELECT to_char(occurred_at, 'YYYY-MM-DD HH24:MI') " + ...
                "FROM lab.artifact_disposition WHERE artifact_id = " + LabScratchDb.quote(aid))), ...
                "2026-11-01 14:05", "the day picked and the time typed, in this computer's zone");

            tc.chooseTab("artifacts");
            later = fx.addArtifact(w, w.EventId);   % not on the tab until it is read again
            shown = @() ismember(later, LabScratchDb.column(m.Tables.artifacts.Data, "artifact_id"));
            tc.assertFalse(shown());
            obs = tc.withWindow("File disposition", ...
                @() setappdata(groot, "TagGuiTests_saved", tc.App.showFileDispositionDialog(aid)), ...
                @(f, obs) local_steps(f, obs, "restored", "09:30"));
            saved = getappdata(groot, "TagGuiTests_saved");
            rmappdata(groot, "TagGuiTests_saved");
            tc.verifyEqual(obs("choices"), "restored", "a file recorded as deleted");
            tc.verifyTrue(saved, "Save wrote a disposition");
            tc.verifyTrue(shown(), "the Artifacts tab was read again");
            tc.verifyEqual(LabScratchDb.column(db.getArtifactDispositions(ArtifactId=aid), "disposition"), ...
                ["restored"; "deleted"], "newest first");

            function local_steps(f, obs, kind, hhmm)
                kindDd = findall(f, "Type", "uidropdown");
                obs("choices") = reshape(string(kindDd.Items), [], 1);
                tc.chooseIn(kindDd, kind);
                day = findall(f, "Type", "uidatepicker");
                day.Value = datetime(2026, 11, 1, "TimeZone", "local");
                tc.typeIn(findall(f, "Type", "uieditfield", "Tooltip", ...
                    "The time it happened, HH:mm (24-hour)"), hhmm);
                tc.pressOn(findall(f, "Type", "uibutton", "Text", "Save"));
            end
        end

        function integrityReportOffersTheFileActions(tc)
            % The integrity report has File… (Ctrl+Shift+F) and Find files…
            % (Ctrl+F). File… needs a finding about a file; Ctrl+F on such
            % a finding looks for that one file.
            w = tc.Fx.makeWorld("gui-report", 1);
            aid = w.ArtifactIds(1);         % never verified: a finding about its file
            A = tc.Fx.Db.getArtifacts(ArtifactId=aid);
            rel = string(A.relative_path(1));
            rep = tc.openReport();
            for txt = ["File…", "Find files…", "Refresh"]
                tc.verifyNumElements(findall(rep, "Type", "uibutton", "Text", txt), 1, txt);
            end
            list = findall(rep, "Type", "uitable");
            list.Selection = [];
            TagGuiTests.key(rep, "f", {'control', 'shift'}, char(6));
            a = TagGuiTests.alerts();
            tc.assertNumElements(a, 1);
            tc.verifyEqual(a.Title, "File disposition");
            tc.verifyEqual(a.Message, "Select a finding about a file first.");
            tc.dismissAlertDialog(rep);

            r = find(string(list.Data.Check) == "artifact_never_verified" & ...
                string(list.Data.Subject) == aid, 1);
            tc.assertNotEmpty(r, "the report lists artifact " + aid + " as never verified");
            list.Selection = r;
            obs = tc.withWindow("Find missing files", ...
                @() TagGuiTests.key(rep, "f", {'control'}, char(6)), ...
                @(f, obs) local_look(f, obs));
            parts = split(rel, "/");
            tc.verifyEqual(obs("head"), "Looking for " + parts(end) + " (animal " + w.SubjectId + ")", ...
                "the file by its name and animal, not by its id");
            tc.verifyEqual(obs("columns"), ["File", "Animal", "Expected at", "Found at", "Size", ...
                "Result", "What this means"], "plain columns until technical details are asked for");
            tc.verifyEqual(obs("listed"), aid, "only the selected finding's file");
            tc.verifyEqual(obs("result"), "Needs a name pattern", ...
                "a file registered without its size is looked for by name only, and says so");
            tc.verifySubstring(obs("meaning"), "artifact_never_verified: ", ...
                "with technical details, the row shows the finding it came from");

            function local_look(f, obs)
                bold = findall(f, "Type", "uilabel", "FontWeight", "bold");
                obs("head") = string(bold(1).Text);
                dlgTable = findall(f, "Type", "uitable");
                obs("columns") = string(dlgTable.Data.Properties.VariableNames);
                obs("result") = string(dlgTable.Data.Result(1));
                tc.tick(findall(f, "Tag", "details"));
                D = dlgTable.Data;
                obs("listed") = reshape(string(D.Artifact), [], 1);
                obs("meaning") = string(D.("What this means")(1));
                TagGuiTests.key(f, "escape", {});
            end
        end

        function findFilesRecordsAMoveAndAFileThatCameBack(tc)
            % Find missing files: a file that moved within the storage root
            % is found by its size and checksum (a file of the same size
            % with other bytes is not), and Update location writes its new
            % row, the check and the 'moved' disposition; a file back at
            % its own path gets an 'ok' check. Each write is confirmed
            % first, in plain words, and summed up after. The old row and
            % its path stay (the history), and the file is not touched.
            db = tc.Fx.Db;
            fx = tc.Fx;
            w = fx.makeWorld("gui-find", 0);
            mount = string(tempname);
            mkdir(mount);
            tc.addTeardown(@() rmdir(mount, "s"));
            base = "mt/" + w.Key;
            relOld = base + "/old.dat";
            relNew = base + "/archive/moved.dat";
            relBack = base + "/back.dat";
            bytesA = uint8(char("moved file of " + w.Key));
            bytesB = uint8(char("file that came back, " + w.Key));
            decoy = bytesA;
            decoy(end) = decoy(end) + 1;            % same size, other bytes
            TagGuiTests.writeBytes(mount, relNew, bytesA);
            TagGuiTests.writeBytes(mount, relBack, bytesB);
            TagGuiTests.writeBytes(mount, base + "/decoy.dat", decoy);
            movedFile = fullfile(mount, "mt", w.Key, "archive", "moved.dat");
            chkA = CarasLabDB.fileChecksum(movedFile);
            chkB = CarasLabDB.fileChecksum(fullfile(mount, "mt", w.Key, "back.dat"));
            before = dir(movedFile);
            add = @(rel, chk, n) db.addArtifact(ProducedByEventId=w.EventId, StorageRootId=fx.RootId, ...
                RelativePath=rel, Checksum=chk, SizeBytes=n, Role="raw", Format="dat", ...
                SubjectId=w.SubjectId, SessionId=w.SessionId);
            aMoved = add(relOld, chkA, numel(bytesA));
            aBack = add(relBack, chkB, numel(bytesB));
            missedAt = dateshift(datetime("now", "TimeZone", "local") - hours(3), "start", "minute");
            db.addArtifactVerification(ArtifactId=aMoved, Status="missing", VerifiedAt=missedAt);
            db.addArtifactVerification(ArtifactId=aBack, Status="missing", VerifiedAt=missedAt);

            obs = tc.withWindow("Find missing files", ...
                @() setappdata(groot, "TagGuiTests_found", tc.App.showFindFileDialog([aMoved; aBack])), ...
                @(f, obs) local_steps(f, obs));
            n = getappdata(groot, "TagGuiTests_found");
            rmappdata(groot, "TagGuiTests_found");

            tc.verifyEqual(obs("before"), ["Not searched yet"; "Not searched yet"]);
            tc.verifyEqual(obs("nMoved"), 1, "the moved file is found once; the decoy is not");
            tc.verifyEqual(obs("movedResult"), "Verified match");
            tc.verifyTrue(startsWith(obs("status"), "Search complete. "), obs("status"));
            tc.verifySubstring(obs("status"), "Listed 3 file(s) in ");
            tc.verifySubstring(obs("status"), "Read 3 of 3 candidate(s)", ...
                "the moved file's size: it and the decoy; the other file's size: it");
            tc.verifySubstring(obs("status"), "Found 2.");
            tc.verifyTrue(endsWith(obs("foundAt"), ":" + relNew));
            tc.verifyEqual(obs("time"), string(missedAt, "HH:mm"), ...
                "'Moved no later than' starts at the check that did not find it");
            tc.verifySubstring(obs("note"), "Found by its checksum at ");
            tc.verifySubstring(obs("note"), "Never checked ok at its old path");
            q = obs("questions");
            tc.assertNumElements(q, 2, "each write asks first");
            tc.verifySubstring(q(1), "Original location:" + newline + "    ");
            tc.verifySubstring(q(1), ":" + relOld);
            tc.verifySubstring(q(1), "New location:" + newline + "    ");
            tc.verifySubstring(q(1), "Animal: " + w.SubjectId);
            tc.verifySubstring(q(1), "Match: verified");
            tc.verifySubstring(q(1), "The actual experimental file will not be moved, renamed, " + ...
                "modified, or deleted.");
            tc.verifySubstring(q(1), "a new artifact row for it there", "the technical details are there too");
            tc.verifySubstring(q(2), "is back at its original location");
            s = obs("summaries");
            tc.assertNumElements(s, 2, "each write is summed up");
            tc.verifyEqual(obs("summaryTitles"), ["File location updated", "File location updated"]);
            tc.verifySubstring(s(1), "File location successfully updated.");
            tc.verifySubstring(s(1), "Original location: ");
            tc.verifySubstring(s(1), ":" + relOld);
            tc.verifySubstring(s(1), "New location: ");
            tc.verifySubstring(s(1), "was not modified");
            tc.verifySubstring(s(1), "The move is in its history: recorded ");
            tc.verifySubstring(s(2), "File confirmed at its original location.");
            tc.verifyEqual(obs("after"), ["Recorded"; "Recorded"], "both rows are recorded");
            tc.verifyEqual(n, 2, "the dialog returns the number of files recorded");

            L = db.getArtifactDispositions(ArtifactId=aMoved);
            tc.assertEqual(height(L), 1);
            tc.verifyEqual(string(L.disposition(1)), "moved");
            succ = string(L.successor_artifact_id(1));
            tc.verifyEqual(string(fx.scalar("SELECT (occurred_at = " + CarasLabDB.sqlLiteral(missedAt) + ...
                ")::text FROM lab.artifact_disposition WHERE artifact_id = " + LabScratchDb.quote(aMoved))), ...
                "true", "occurred_at is the check that did not find the file");
            S = db.getArtifacts(ArtifactId=succ, PresentOnly=true);
            tc.assertEqual(height(S), 1, "the new row is present");
            tc.verifyEqual(string(S.relative_path(1)), relNew);
            tc.verifyEqual(string(S.checksum(1)), chkA);
            tc.verifyEqual(string(S.produced_by_event_id(1)), w.EventId);
            tc.verifyEqual(string(S.subject_id(1)), w.SubjectId, "the same animal");
            tc.verifyEqual(string(S.session_id(1)), w.SessionId, "the same session");
            tc.verifyEqual(double(S.size_bytes(1)), numel(bytesA));
            V = db.getArtifactVerifications(ArtifactId=succ);
            tc.verifyEqual(LabScratchDb.column(V, "status"), "ok");
            tc.verifyEqual(LabScratchDb.column(V, "observed_checksum"), chkA);
            V = db.getArtifactVerifications(ArtifactId=aBack);
            tc.verifyEqual(LabScratchDb.column(V, "status"), ["ok"; "missing"], "newest first");
            tc.verifyEmpty(db.getArtifactDispositions(ArtifactId=aBack), "a file back in place is not disposed of");
            I = fx.integrity([aMoved; aBack; succ], ["artifact_verification_failed", "artifact_never_verified"]);
            tc.verifyEqual(height(I), 0, "neither file has a finding left");

            % The history: the old row is still there, active, at its old
            % path, with its 'missing' check; the file was only read.
            O = db.getArtifacts(ArtifactId=aMoved, ActiveOnly=true);
            tc.assertEqual(height(O), 1, "the original row stays active");
            tc.verifyEqual(string(O.relative_path(1)), relOld, "and keeps the original location");
            tc.verifyEqual(LabScratchDb.column(db.getArtifactVerifications(ArtifactId=aMoved), "status"), ...
                "missing", "the check that did not find it is kept");
            after = dir(movedFile);
            tc.verifyEqual(after.bytes, before.bytes, "the file's size is unchanged");
            tc.verifyEqual(after.datenum, before.datenum, "the file was not written");
            tc.verifyEqual(CarasLabDB.fileChecksum(movedFile), chkA, "the file's bytes are unchanged");

            function local_steps(f, obs)
                list = findall(f, "Type", "uitable");
                obs("before") = reshape(string(list.Data.Result), [], 1);
                tc.typeIn(findall(f, "Tag", "mount"), char(mount));
                status = findall(f, "Tag", "status");
                tc.pressOn(findall(f, "Tag", "search"));
                obs("status") = string(status.Text);
                D = list.Data;
                isMoved = TagGuiTests.rowsAbout(D, relOld) & strlength(string(D.("Found at"))) > 0;
                obs("nMoved") = nnz(isMoved);
                rMoved = find(isMoved, 1);
                obs("foundAt") = string(D.("Found at")(rMoved));
                obs("movedResult") = string(D.Result(rMoved));
                tc.chooseIn(list, [rMoved 1]);
                timeBox = findall(f, "Tag", "time");
                noteBox = findall(f, "Tag", "note");
                obs("time") = string(timeBox.Value);
                obs("note") = string(noteBox.Value);
                record = findall(f, "Tag", "record");
                setappdata(groot, "TagGuiTests_alerts", []);
                setappdata(groot, "TagGuiTests_confirmAnswer", "Update location");
                tc.pressOn(record);
                tc.dismissAlert(f);
                rBack = find(TagGuiTests.rowsAbout(list.Data, relBack) & ...
                    strlength(string(list.Data.("Found at"))) > 0, 1);
                tc.chooseIn(list, [rBack 1]);
                setappdata(groot, "TagGuiTests_confirmAnswer", "Confirm");
                tc.pressOn(record);
                tc.dismissAlert(f);
                setappdata(groot, "TagGuiTests_confirmAnswer", []);
                obs("after") = reshape(string(list.Data.Result), [], 1);
                c = getappdata(groot, "TagGuiTests_confirms");
                obs("questions") = reshape([c.Message], [], 1);
                a = TagGuiTests.alerts();
                obs("summaries") = reshape([strings(1, 0), a.Message], [], 1);
                obs("summaryTitles") = [strings(1, 0), a.Title];
                TagGuiTests.key(f, "escape", {});
            end
        end

        function findFilesByNamePattern(tc)
            % Name pattern: only files whose name matches are candidates,
            % for every file looked for; a file with no recorded size is
            % looked for only with a pattern; Ignore case decides letter
            % case; a name match with other bytes is not a find; an invalid
            % pattern is refused before anything is read. The status line
            % says what was listed, read and found.
            db = tc.Fx.Db;
            fx = tc.Fx;
            w = fx.makeWorld("gui-name", 0);
            mount = string(tempname);
            mkdir(mount);
            tc.addTeardown(@() rmdir(mount, "s"));
            base = "mt/" + w.Key;
            bytesN = uint8(char("no size recorded, " + w.Key));
            bytesS = uint8(char("sized file, " + w.Key));
            TagGuiTests.writeBytes(mount, base + "/renamed/NoSize-2026.dat", bytesN);
            TagGuiTests.writeBytes(mount, base + "/renamed/nosize-copy.dat", [bytesN, uint8('x')]);
            TagGuiTests.writeBytes(mount, base + "/moved/other.bin", bytesS);
            chkN = CarasLabDB.fileChecksum(fullfile(mount, "mt", w.Key, "renamed", "NoSize-2026.dat"));
            chkS = CarasLabDB.fileChecksum(fullfile(mount, "mt", w.Key, "moved", "other.bin"));
            relNo = base + "/nosize.dat";
            relSized = base + "/sized.bin";
            aNo = db.addArtifact(ProducedByEventId=w.EventId, StorageRootId=fx.RootId, ...
                RelativePath=relNo, Checksum=chkN, Role="raw", Format="dat", ...
                SubjectId=w.SubjectId, SessionId=w.SessionId);
            aSized = db.addArtifact(ProducedByEventId=w.EventId, StorageRootId=fx.RootId, ...
                RelativePath=relSized, Checksum=chkS, SizeBytes=numel(bytesS), ...
                Role="raw", Format="bin", SubjectId=w.SubjectId, SessionId=w.SessionId);

            obs = tc.withWindow("Find missing files", @() tc.App.showFindFileDialog([aNo; aSized]), ...
                @(f, obs) local_steps(f, obs));

            tc.verifyEqual(obs("initial"), "Needs a name pattern");
            tc.verifySubstring(obs("noPattern"), "give a name pattern");
            tc.verifyEqual(obs("sizedNoPattern"), "Verified match", "without a pattern, by size");
            tc.verifySubstring(obs("statusNoPattern"), "Listed 3 file(s) in 5 folder(s)");
            tc.verifySubstring(obs("statusNoPattern"), "Read 1 of 1 candidate(s)");
            bad = obs("badAlert");
            tc.verifySubstring(bad(1), "not a valid regular expression: a ( is not closed", "pattern '('");
            tc.verifySubstring(bad(2), "not a valid regular expression: a [ is not closed", "pattern 'a[b'");
            tc.verifyEqual(obs("caseResult"), "No match", ...
                "case-sensitive: NoSize-2026.dat is not a candidate, nosize-copy.dat has other bytes");
            tc.verifySubstring(obs("caseState"), "named like /^nosize/");
            tc.verifyEqual(obs("nFound"), 1, "a name match with other bytes is not a find");
            tc.verifyTrue(endsWith(obs("foundAt"), ":" + base + "/renamed/NoSize-2026.dat"));
            tc.verifySubstring(obs("sizedWithPattern"), "named like /^nosize/ (any case)", ...
                "the pattern applies to every file looked for");
            tc.verifySubstring(obs("statusPattern"), "; 2 named like /^nosize/ (any case)");
            tc.verifySubstring(obs("statusPattern"), "Read 2 of 2 candidate(s)");
            tc.verifySubstring(obs("statusPattern"), "Found 1.");

            L = db.getArtifactDispositions(ArtifactId=aNo);
            tc.assertEqual(height(L), 1, "the file found by name and checksum was recorded");
            tc.verifyEqual(string(L.disposition(1)), "moved");
            S = db.getArtifacts(ArtifactId=string(L.successor_artifact_id(1)));
            tc.verifyEqual(LabScratchDb.column(S, "relative_path"), base + "/renamed/NoSize-2026.dat");

            function local_steps(f, obs)
                list = findall(f, "Type", "uitable");
                pick = @(rel) find(TagGuiTests.rowsAbout(list.Data, rel), 1);
                resultOf = @(rel) string(list.Data.Result(pick(rel)));
                stateOf = @(rel) string(list.Data.("What this means")(pick(rel)));
                status = findall(f, "Tag", "status");
                search = findall(f, "Tag", "search");
                pattern = findall(f, "Tag", "pattern");
                anyCase = findall(f, "Type", "uicheckbox", "Text", "Ignore case");
                obs("initial") = resultOf(relNo);
                tc.typeIn(findall(f, "Tag", "mount"), char(mount));
                tc.pressOn(search);
                obs("noPattern") = stateOf(relNo);
                obs("sizedNoPattern") = resultOf(relSized);
                obs("statusNoPattern") = string(status.Text);

                % "(" is accepted by regexp itself without an error; the
                % dialog refuses it (an unclosed group), as it does "a[b".
                bad = strings(1, 0);
                for typo = ["(", "a[b"]
                    tc.typeIn(pattern, typo);
                    setappdata(groot, "TagGuiTests_alerts", []);
                    tc.pressOn(search);
                    a = TagGuiTests.alerts();
                    bad(end+1) = strjoin([strings(1, 0), a.Message], newline); %#ok<AGROW>
                    if ~isempty(a)
                        tc.dismissAlert(f);
                    end
                end
                obs("badAlert") = bad;

                tc.typeIn(pattern, "^nosize");
                anyCase.Value = false;
                tc.pressOn(search);
                obs("caseResult") = resultOf(relNo);
                obs("caseState") = stateOf(relNo);
                anyCase.Value = true;
                tc.pressOn(search);
                D = list.Data;
                found = TagGuiTests.rowsAbout(D, relNo) & string(D.Result) == "Verified match";
                obs("nFound") = nnz(found);
                r = find(found, 1);
                obs("foundAt") = string(D.("Found at")(r));
                obs("sizedWithPattern") = stateOf(relSized);
                obs("statusPattern") = string(status.Text);

                tc.chooseIn(list, [r 1]);
                setappdata(groot, "TagGuiTests_confirmAnswer", "Update location");
                tc.pressOn(findall(f, "Tag", "record"));
                tc.dismissAlert(f);
                setappdata(groot, "TagGuiTests_confirmAnswer", []);
                TagGuiTests.key(f, "escape", {});
            end
        end

        function findFilesTellsCopiesAndLookalikesApart(tc)
            % Two identical copies are "Multiple matches": a person must pick
            % one deliberately (the plain "Update location" answer writes
            % nothing; the confirmation warns and asks "Use this copy"). A
            % file with the recording's name and size but other contents is
            % a "Different file" and cannot be used.
            db = tc.Fx.Db;
            fx = tc.Fx;
            w = fx.makeWorld("gui-copies", 0);
            mount = string(tempname);
            mkdir(mount);
            tc.addTeardown(@() rmdir(mount, "s"));
            base = "mt/" + w.Key;
            relOld = base + "/old/rec.dat";
            bytes = uint8(char("recording with two copies, " + w.Key));
            other = bytes;
            other(1) = other(1) + 1;                    % same size, other bytes
            TagGuiTests.writeBytes(mount, base + "/a/rec.dat", other);
            TagGuiTests.writeBytes(mount, base + "/b/rec_copy1.dat", bytes);
            TagGuiTests.writeBytes(mount, base + "/c/rec_copy2.dat", bytes);
            chk = CarasLabDB.fileChecksum(fullfile(mount, "mt", w.Key, "b", "rec_copy1.dat"));
            aid = db.addArtifact(ProducedByEventId=w.EventId, StorageRootId=fx.RootId, ...
                RelativePath=relOld, Checksum=chk, SizeBytes=numel(bytes), Role="raw", ...
                Format="dat", SubjectId=w.SubjectId, SessionId=w.SessionId);

            obs = tc.withWindow("Find missing files", @() tc.App.showFindFileDialog(aid), ...
                @(f, obs) local_steps(f, obs));

            tc.verifyEqual(sort(obs("results")), sort(["Different file"; ...
                "Multiple matches (1 of 2)"; "Multiple matches (2 of 2)"]));
            tc.verifySubstring(obs("lookalike"), "Same name and size, but different contents");
            tc.verifyEqual(obs("lookalikeAlert"), "Not the same file");
            tc.verifyEqual(obs("writtenAfterPlainAnswer"), 0, ...
                "with several copies the usual answer is not taken: nothing written");
            q = obs("question");
            tc.verifySubstring(q, "Caution: 2 identical copies were found.");
            L = db.getArtifactDispositions(ArtifactId=aid);
            tc.assertEqual(height(L), 1, "the copy chosen deliberately was recorded");
            S = db.getArtifacts(ArtifactId=string(L.successor_artifact_id(1)));
            tc.verifyEqual(LabScratchDb.column(S, "relative_path"), obs("chosen"));

            function local_steps(f, obs)
                list = findall(f, "Type", "uitable");
                tc.typeIn(findall(f, "Tag", "mount"), char(mount));
                tc.pressOn(findall(f, "Tag", "search"));
                D = list.Data;
                obs("results") = reshape(string(D.Result), [], 1);
                record = findall(f, "Tag", "record");

                rLook = find(string(D.Result) == "Different file", 1);
                obs("lookalike") = string(D.("What this means")(rLook));
                tc.chooseIn(list, [rLook 1]);
                setappdata(groot, "TagGuiTests_alerts", []);
                tc.pressOn(record);
                a = TagGuiTests.alerts();
                obs("lookalikeAlert") = [strings(1, 0), a.Title];
                tc.dismissAlert(f);

                rCopy = find(startsWith(string(D.Result), "Multiple matches"), 1);
                found = string(D.("Found at")(rCopy));
                obs("chosen") = extractAfter(found, ":");
                tc.chooseIn(list, [rCopy 1]);
                setappdata(groot, "TagGuiTests_confirmAnswer", "Update location");
                tc.pressOn(record);
                obs("writtenAfterPlainAnswer") = height(db.getArtifactDispositions(ArtifactId=aid));
                setappdata(groot, "TagGuiTests_confirms", []);
                setappdata(groot, "TagGuiTests_confirmAnswer", "Use this copy");
                tc.pressOn(record);
                tc.dismissAlert(f);
                setappdata(groot, "TagGuiTests_confirmAnswer", []);
                c = getappdata(groot, "TagGuiTests_confirms");
                obs("question") = string(c(1).Message);
                TagGuiTests.key(f, "escape", {});
            end
        end

        function findFilesRefusesAFileThatChangedSinceItWasChecked(tc)
            % A verified match is looked at again before it is used: one
            % deleted, or one whose size changed, since the search is
            % refused with nothing written, and the row says to search
            % again.
            db = tc.Fx.Db;
            fx = tc.Fx;
            w = fx.makeWorld("gui-stale", 0);
            mount = string(tempname);
            mkdir(mount);
            tc.addTeardown(@() rmdir(mount, "s"));
            base = "mt/" + w.Key;
            bytesA = uint8(char("deleted after the search, " + w.Key));
            bytesB = uint8(char("grown after the search, " + w.Key));
            TagGuiTests.writeBytes(mount, base + "/x/a.dat", bytesA);
            TagGuiTests.writeBytes(mount, base + "/x/b.dat", bytesB);
            add = @(rel, file, n) db.addArtifact(ProducedByEventId=w.EventId, StorageRootId=fx.RootId, ...
                RelativePath=rel, Checksum=CarasLabDB.fileChecksum(file), SizeBytes=n, Role="raw", ...
                Format="dat", SubjectId=w.SubjectId, SessionId=w.SessionId);
            fileA = fullfile(mount, "mt", w.Key, "x", "a.dat");
            fileB = fullfile(mount, "mt", w.Key, "x", "b.dat");
            aA = add(base + "/a.dat", fileA, numel(bytesA));
            aB = add(base + "/b.dat", fileB, numel(bytesB));

            obs = tc.withWindow("Find missing files", @() tc.App.showFindFileDialog([aA; aB]), ...
                @(f, obs) local_steps(f, obs));

            tc.verifyEqual(obs("titles"), ["File changed since it was checked", ...
                "File changed since it was checked"]);
            tc.verifySubstring(obs("messages"), "is no longer there");
            tc.verifySubstring(obs("messages"), "has changed (its size is not what it was)");
            tc.verifyEqual(obs("results"), ["Changed since checked"; "Changed since checked"]);
            tc.verifyEqual(obs("confirms"), 0, "nothing is offered for confirmation");
            tc.verifyEmpty(db.getArtifactDispositions(ArtifactId=aA), "nothing written");
            tc.verifyEmpty(db.getArtifactDispositions(ArtifactId=aB), "nothing written");

            function local_steps(f, obs)
                list = findall(f, "Type", "uitable");
                tc.typeIn(findall(f, "Tag", "mount"), char(mount));
                tc.pressOn(findall(f, "Tag", "search"));
                record = findall(f, "Tag", "record");
                setappdata(groot, "TagGuiTests_alerts", []);
                setappdata(groot, "TagGuiTests_confirmAnswer", "Update location");
                delete(fileA);
                tc.chooseIn(list, [find(TagGuiTests.rowsAbout(list.Data, base + "/a.dat"), 1) 1]);
                tc.pressOn(record);
                tc.dismissAlert(f);
                TagGuiTests.writeBytes(mount, base + "/x/b.dat", [bytesB, uint8('!')]);
                tc.chooseIn(list, [find(TagGuiTests.rowsAbout(list.Data, base + "/b.dat"), 1) 1]);
                tc.pressOn(record);
                tc.dismissAlert(f);
                setappdata(groot, "TagGuiTests_confirmAnswer", []);
                a = TagGuiTests.alerts();
                obs("titles") = [strings(1, 0), a.Title];
                obs("messages") = strjoin([strings(1, 0), a.Message], newline);
                obs("results") = reshape(string(list.Data.Result), [], 1);
                obs("confirms") = numel(getappdata(groot, "TagGuiTests_confirms"));
                TagGuiTests.key(f, "escape", {});
            end
        end

        function findFilesLooksAtTheFileAgainAfterTheConfirmation(tc)
            % The question may stay on the screen for minutes. A file
            % deleted, or modified (same size, same bytes, another
            % modification time), while it does is refused once the person
            % has answered: the question was asked, and nothing is written.
            db = tc.Fx.Db;
            fx = tc.Fx;
            w = fx.makeWorld("gui-late", 0);
            mount = string(tempname);
            mkdir(mount);
            tc.addTeardown(@() rmdir(mount, "s"));
            tc.addTeardown(@() setappdata(groot, "TagGuiTests_confirmHook", []));
            base = "mt/" + w.Key;
            bytesA = uint8(char("deleted while the question was open, " + w.Key));
            bytesB = uint8(char("touched while the question was open, " + w.Key));
            TagGuiTests.writeBytes(mount, base + "/x/a.dat", bytesA);
            TagGuiTests.writeBytes(mount, base + "/x/b.dat", bytesB);
            add = @(rel, file, n) db.addArtifact(ProducedByEventId=w.EventId, StorageRootId=fx.RootId, ...
                RelativePath=rel, Checksum=CarasLabDB.fileChecksum(file), SizeBytes=n, Role="raw", ...
                Format="dat", SubjectId=w.SubjectId, SessionId=w.SessionId);
            fileA = fullfile(mount, "mt", w.Key, "x", "a.dat");
            fileB = fullfile(mount, "mt", w.Key, "x", "b.dat");
            aA = add(base + "/a.dat", fileA, numel(bytesA));
            aB = add(base + "/b.dat", fileB, numel(bytesB));
            nBefore = fx.scalar("SELECT count(*)::text FROM lab.artifact WHERE subject_id = " + ...
                LabScratchDb.quote(w.SubjectId));

            obs = tc.withWindow("Find missing files", @() tc.App.showFindFileDialog([aA; aB]), ...
                @(f, obs) local_steps(f, obs));

            tc.verifyEqual(obs("found"), ["Verified match"; "Verified match"], ...
                "both files were verified matches when the question was asked");
            tc.verifyEqual(obs("confirms"), 2, "each question was asked: the first look found the file as it was");
            tc.verifyTrue(obs("touched"), "the modification time could be set");
            tc.verifyEqual(obs("titles"), ["File changed since it was checked", ...
                "File changed since it was checked"]);
            tc.verifySubstring(obs("messages"), "is no longer there");
            tc.verifySubstring(obs("messages"), "has changed (it was modified)");
            tc.verifyEqual(obs("results"), ["Changed since checked"; "Changed since checked"]);
            tc.verifyEmpty(db.getArtifactDispositions(ArtifactId=aA), "nothing written");
            tc.verifyEmpty(db.getArtifactDispositions(ArtifactId=aB), "nothing written");
            tc.verifyEmpty(db.getArtifactVerifications(ArtifactId=aA), "no check recorded");
            tc.verifyEmpty(db.getArtifactVerifications(ArtifactId=aB), "no check recorded");
            tc.verifyEqual(fx.scalar("SELECT count(*)::text FROM lab.artifact WHERE subject_id = " + ...
                LabScratchDb.quote(w.SubjectId)), nBefore, "no row was added for the new place");

            function local_steps(f, obs)
                list = findall(f, "Type", "uitable");
                tc.typeIn(findall(f, "Tag", "mount"), char(mount));
                tc.pressOn(findall(f, "Tag", "search"));
                record = findall(f, "Tag", "record");
                rA = find(TagGuiTests.rowsAbout(list.Data, base + "/a.dat"), 1);
                rB = find(TagGuiTests.rowsAbout(list.Data, base + "/b.dat"), 1);
                obs("found") = reshape(string(list.Data.Result([rA rB])), [], 1);
                setappdata(groot, "TagGuiTests_alerts", []);
                setappdata(groot, "TagGuiTests_confirmAnswer", "Update location");
                setappdata(groot, "TagGuiTests_confirmHook", @() delete(fileA));
                tc.chooseIn(list, [rA 1]);
                tc.pressOn(record);
                tc.dismissAlert(f);
                obs("touched") = false;
                setappdata(groot, "TagGuiTests_confirmHook", @() local_touch(obs));
                tc.chooseIn(list, [find(TagGuiTests.rowsAbout(list.Data, base + "/b.dat"), 1) 1]);
                tc.pressOn(record);
                tc.dismissAlert(f);
                setappdata(groot, "TagGuiTests_confirmHook", []);
                setappdata(groot, "TagGuiTests_confirmAnswer", []);
                a = TagGuiTests.alerts();
                obs("titles") = [strings(1, 0), a.Title];
                obs("messages") = strjoin([strings(1, 0), a.Message], newline);
                obs("results") = reshape(string(list.Data.Result), [], 1);
                obs("confirms") = numel(getappdata(groot, "TagGuiTests_confirms"));
                TagGuiTests.key(f, "escape", {});
            end

            function local_touch(obs)
                obs("touched") = TagGuiTests.setBack(fileB);
            end
        end

        function findFilesDoesNotUseAFileThatChangedWhileItWasRead(tc)
            % A file modified while its bytes are read (here: its
            % modification time, the bytes and the size stay) is not a
            % verified match, whatever its checksum came to: it is a
            % possible match that says why, and it cannot be recorded.
            db = tc.Fx.Db;
            fx = tc.Fx;
            w = fx.makeWorld("gui-midread", 0);
            mount = string(tempname);
            mkdir(mount);
            tc.addTeardown(@() rmdir(mount, "s"));
            tc.addTeardown(@() setappdata(groot, "TagGuiTests_progressHook", []));
            base = "mt/" + w.Key;
            bytesC = uint8(char("touched while it was read, " + w.Key));
            TagGuiTests.writeBytes(mount, base + "/x/c.dat", bytesC);
            fileC = fullfile(mount, "mt", w.Key, "x", "c.dat");
            aC = db.addArtifact(ProducedByEventId=w.EventId, StorageRootId=fx.RootId, ...
                RelativePath=base + "/c.dat", Checksum=CarasLabDB.fileChecksum(fileC), ...
                SizeBytes=numel(bytesC), Role="raw", Format="dat", SubjectId=w.SubjectId, ...
                SessionId=w.SessionId);
            % The app asks about Stop once before it looks at the file and
            % once after each chunk read: the second time is in mid-read.
            seen = containers.Map({'asked', 'touched'}, {0, false});
            setappdata(groot, "TagGuiTests_progressHook", @(d) TagGuiTests.touchInMidRead(d, fileC, seen));

            obs = tc.withWindow("Find missing files", @() tc.App.showFindFileDialog(aC), ...
                @(f, obs) local_steps(f, obs));

            tc.verifyEqual(seen("asked"), 2, "one candidate: asked before the read and after its one chunk");
            tc.verifyTrue(seen("touched"), "the modification time could be set in mid-read");
            tc.verifyEqual(obs("result"), "Possible match", "not a verified match");
            tc.verifySubstring(obs("state"), "its contents could not be read: it changed while it was read");
            tc.verifySubstring(obs("status"), "1 file(s) could not be read");
            tc.verifyEqual(obs("alertTitle"), "Not verified", "and it cannot be recorded");
            tc.verifyEqual(obs("confirms"), 0, "nothing is offered for confirmation");
            tc.verifyEmpty(db.getArtifactDispositions(ArtifactId=aC), "nothing written");
            tc.verifyEmpty(db.getArtifactVerifications(ArtifactId=aC), "no check recorded");

            function local_steps(f, obs)
                list = findall(f, "Type", "uitable");
                tc.typeIn(findall(f, "Tag", "mount"), char(mount));
                tc.pressOn(findall(f, "Tag", "search"));
                setappdata(groot, "TagGuiTests_progressHook", []);
                status = findall(f, "Tag", "status");
                obs("status") = string(status.Text);
                r = find(TagGuiTests.rowsAbout(list.Data, base + "/c.dat"), 1);
                obs("result") = string(list.Data.Result(r));
                obs("state") = string(list.Data.("What this means")(r));
                tc.chooseIn(list, [r 1]);
                setappdata(groot, "TagGuiTests_alerts", []);
                setappdata(groot, "TagGuiTests_confirmAnswer", "Update location");
                tc.pressOn(findall(f, "Tag", "record"));
                a = TagGuiTests.alerts();
                obs("alertTitle") = [strings(1, 0), a.Title];
                tc.dismissAlert(f);
                setappdata(groot, "TagGuiTests_confirmAnswer", []);
                obs("confirms") = numel(getappdata(groot, "TagGuiTests_confirms"));
                TagGuiTests.key(f, "escape", {});
            end
        end

        function findFilesDoesNotSearchAStorageLocationItCannotReach(tc)
            % A storage location that is not there, or that looks like an
            % unmounted share (empty), is refused before anything is read,
            % and nothing is reported missing.
            w = tc.Fx.makeWorld("gui-nas", 1);
            gone = string(tempname);                % never created
            empty = string(tempname);
            mkdir(empty);
            tc.addTeardown(@() rmdir(empty, "s"));
            obs = tc.withWindow("Find missing files", @() tc.App.showFindFileDialog(w.ArtifactIds(1)), ...
                @(f, obs) local_steps(f, obs));
            tc.verifySubstring(obs("gone"), "cannot be reached from this computer");
            tc.verifySubstring(obs("gone"), "has NOT been reported missing");
            tc.verifySubstring(obs("gone"), "Nothing was searched.");
            tc.verifySubstring(obs("empty"), "looks empty");
            tc.verifyEqual(obs("result"), "Needs a name pattern", "the row is as before the search");

            function local_steps(f, obs)
                mountEf = findall(f, "Tag", "mount");
                search = findall(f, "Tag", "search");
                for k = ["gone", "empty"]
                    if k == "gone"
                        tc.typeIn(mountEf, char(gone));
                    else
                        tc.typeIn(mountEf, char(empty));
                    end
                    setappdata(groot, "TagGuiTests_alerts", []);
                    tc.pressOn(search);
                    a = TagGuiTests.alerts();
                    obs(char(k)) = strjoin([strings(1, 0), a.Message], newline);
                    if ~isempty(a)
                        tc.dismissAlert(f);
                    end
                end
                list = findall(f, "Type", "uitable");
                obs("result") = string(list.Data.Result(1));
                TagGuiTests.key(f, "escape", {});
            end
        end

        function findFilesSaysASearchIsIncompleteAndAFileIsUnverified(tc)
            % A folder that cannot be opened makes a search incomplete, never
            % a "No match"; a candidate that cannot be read is a "Possible
            % match", which cannot be used. Needs permissions that hold
            % (not Windows, not root).
            tc.assumeFalse(ispc, "chmod permissions are a Unix test");
            db = tc.Fx.Db;
            fx = tc.Fx;
            w = fx.makeWorld("gui-perm", 0);
            mount = string(tempname);
            mkdir(mount);
            base = "mt/" + w.Key;
            bytesL = uint8(char("in a locked folder, " + w.Key));
            bytesU = uint8(char("an unreadable file, another size, " + w.Key));   % not l.dat's size
            TagGuiTests.writeBytes(mount, base + "/locked/l.dat", bytesL);
            TagGuiTests.writeBytes(mount, base + "/open/u.dat", bytesU);
            locked = fullfile(mount, "mt", w.Key, "locked");
            fileU = fullfile(mount, "mt", w.Key, "open", "u.dat");
            add = @(rel, file, n) db.addArtifact(ProducedByEventId=w.EventId, StorageRootId=fx.RootId, ...
                RelativePath=rel, Checksum=CarasLabDB.fileChecksum(file), SizeBytes=n, Role="raw", ...
                Format="dat", SubjectId=w.SubjectId, SessionId=w.SessionId);
            aL = add(base + "/l.dat", fullfile(locked, "l.dat"), numel(bytesL));
            aU = add(base + "/u.dat", fileU, numel(bytesU));
            system("chmod 000 '" + locked + "' '" + fileU + "'");
            tc.addTeardown(@() rmdir(mount, "s"));
            tc.addTeardown(@() system("chmod 755 '" + locked + "'; chmod 644 '" + fileU + "'"));
            fid = fopen(fileU, "r");
            if fid >= 0
                fclose(fid);
            end
            tc.assumeTrue(fid < 0 && isempty(dir(locked)), ...
                "this account can read files without permission (root?): not testable here");

            obs = tc.withWindow("Find missing files", @() tc.App.showFindFileDialog([aL; aU]), ...
                @(f, obs) local_steps(f, obs));

            tc.verifyTrue(startsWith(obs("status"), "Search incomplete: 1 folder(s) could not be opened"), ...
                obs("status"));
            tc.verifyEqual(obs("locked"), "Search incomplete", "not 'No match'");
            tc.verifySubstring(obs("lockedState"), "This is not a ""no match""");
            tc.verifyEqual(obs("unreadable"), "Possible match");
            tc.verifySubstring(obs("unreadableState"), "could not be opened");
            tc.verifyEqual(obs("alertTitle"), "Not verified");
            tc.verifyEmpty(db.getArtifactDispositions(ArtifactId=aU), "nothing written");
            tc.verifyEmpty(db.getArtifactDispositions(ArtifactId=aL), "nothing written");

            function local_steps(f, obs)
                list = findall(f, "Type", "uitable");
                tc.typeIn(findall(f, "Tag", "mount"), char(mount));
                tc.pressOn(findall(f, "Tag", "search"));
                status = findall(f, "Tag", "status");
                obs("status") = string(status.Text);
                D = list.Data;
                rL = find(TagGuiTests.rowsAbout(D, base + "/l.dat"), 1);
                rU = find(TagGuiTests.rowsAbout(D, base + "/u.dat"), 1);
                obs("locked") = string(D.Result(rL));
                obs("lockedState") = string(D.("What this means")(rL));
                obs("unreadable") = string(D.Result(rU));
                obs("unreadableState") = string(D.("What this means")(rU));
                tc.chooseIn(list, [rU 1]);
                setappdata(groot, "TagGuiTests_alerts", []);
                tc.pressOn(findall(f, "Tag", "record"));
                a = TagGuiTests.alerts();
                obs("alertTitle") = [strings(1, 0), a.Title];
                tc.dismissAlert(f);
                TagGuiTests.key(f, "escape", {});
            end
        end

        function locateFileSaysWhatIsWrongAndWhenItIsFine(tc)
            % Locate file… (Ctrl+O): the file by its name, animal, session
            % and original location; a storage location that cannot be
            % reached is said as such (not "missing") and offers no search;
            % a reachable one without the file says "Recording not found"
            % and offers Find this file; the file in its place is fine; a
            % recorded move is followed to the new location.
            db = tc.Fx.Db;
            fx = tc.Fx;
            m = tc.mainParts();
            w = fx.makeWorld("gui-locate", 0);
            mount = string(tempname);
            mkdir(mount);
            tc.addTeardown(@() rmdir(mount, "s"));
            base = "mt/" + w.Key;
            rel = base + "/old/rec.dat";
            bytes = uint8(char("a recording to locate, " + w.Key));
            TagGuiTests.writeBytes(mount, base + "/old/other.dat", uint8('x'));   % the folder is there
            TagGuiTests.writeBytes(mount, base + "/new/rec.dat", bytes);
            newFile = fullfile(mount, "mt", w.Key, "new", "rec.dat");
            chk = CarasLabDB.fileChecksum(newFile);
            aid = db.addArtifact(ProducedByEventId=w.EventId, StorageRootId=fx.RootId, ...
                RelativePath=rel, Checksum=chk, SizeBytes=numel(bytes), Role="raw", ...
                Format="dat", SubjectId=w.SubjectId, SessionId=w.SessionId);

            tc.chooseTab("events");
            TagGuiTests.key(m.Fig, "o", {'control'}, char(15));
            a = TagGuiTests.alerts();
            tc.assertNumElements(a, 1);
            tc.verifyEqual(a.Title, "Locate file");
            tc.verifySubstring(a.Message, "Artifacts tab");
            tc.dismissAlertDialog(m.Fig);

            obs = tc.withWindow("File location", @() tc.App.showFileAccessDialog(aid), ...
                @(f, obs) local_steps(f, obs));
            tc.verifyEqual(obs("file"), "rec.dat");
            tc.verifyEqual(obs("animal"), w.SubjectId);
            tc.verifyEqual(obs("session"), "sess-" + w.Key);
            tc.verifyTrue(endsWith(obs("expected"), ":" + rel));
            tc.verifyEqual(obs("goneTitle"), "The storage location cannot be reached from this computer.");
            tc.verifySubstring(obs("goneMessage"), "has NOT been reported missing");
            tc.verifyEqual(obs("goneFind"), "off", "no search while the NAS is not there");
            tc.verifyEqual(obs("missingTitle"), "Recording not found at its expected location.");
            tc.verifyEqual(obs("missingFind"), "on", "Find this file is offered");
            tc.verifyEqual(obs("presentTitle"), "The file is at its expected location.");
            tc.verifyEqual(obs("presentFind"), "off");

            % A recorded move is followed to where the file now is.
            delete(fullfile(mount, "mt", w.Key, "old", "rec.dat"));
            db.recordArtifactMove(aid, StorageRootId=fx.RootId, RelativePath=base + "/new/rec.dat", ...
                OccurredAt=datetime("now", "TimeZone", "local"));
            obs = tc.withWindow("File location", @() tc.App.showFileAccessDialog(aid), ...
                @(f, obs) local_again(f, obs));
            tc.verifyEqual(obs("title"), "The file is at its expected location.");
            tc.verifySubstring(obs("message"), "Its move was recorded");
            tc.verifyTrue(endsWith(obs("expected"), ":" + rel), "the original location is still shown");

            function local_steps(f, obs)
                for k = ["file", "animal", "session", "expected"]
                    lbl = findall(f, "Tag", k);
                    obs(char(k)) = string(lbl.Text);
                end
                titleLbl = findall(f, "Tag", "title");
                msg = findall(f, "Tag", "message");
                findBtn = findall(f, "Tag", "find");
                mountEf = findall(f, "Tag", "mount");
                tc.typeIn(mountEf, char(string(tempname)));
                obs("goneTitle") = string(titleLbl.Text);
                obs("goneMessage") = string(msg.Text);
                obs("goneFind") = string(findBtn.Enable);
                tc.typeIn(mountEf, char(mount));
                obs("missingTitle") = string(titleLbl.Text);
                obs("missingFind") = string(findBtn.Enable);
                TagGuiTests.writeBytes(mount, rel, bytes);
                tc.pressOn(findall(f, "Tag", "check"));
                obs("presentTitle") = string(titleLbl.Text);
                obs("presentFind") = string(findBtn.Enable);
                TagGuiTests.key(f, "escape", {});
            end

            function local_again(f, obs)
                tc.typeIn(findall(f, "Tag", "mount"), char(mount));
                titleLbl = findall(f, "Tag", "title");
                msg = findall(f, "Tag", "message");
                expected = findall(f, "Tag", "expected");
                obs("title") = string(titleLbl.Text);
                obs("message") = string(msg.Text);
                obs("expected") = string(expected.Text);
                TagGuiTests.key(f, "escape", {});
            end
        end

        function rowActionsNeedASelectedRow(tc)
            % Ctrl+L (variables) and Ctrl+Delete (retract) act on the
            % selected row only; without one a message says so. Retraction
            % is offered for events and artifacts only.
            m = tc.mainParts();
            tc.chooseTab("events");
            m.Tables.events.Selection = [];
            TagGuiTests.key(m.Fig, "l", {'control'}, char(12));
            tc.dismissAlertDialog(m.Fig);
            TagGuiTests.key(m.Fig, "delete", {'control'});
            tc.dismissAlertDialog(m.Fig);
            a = TagGuiTests.alerts();
            tc.assertNumElements(a, 2);
            tc.verifyEqual([a.Title], ["Variables", "Retract"]);
            tc.verifyEqual([a.Message], ["Select a row first.", "Select a row first."]);

            setappdata(groot, "TagGuiTests_alerts", []);
            tc.chooseTab("subjects");
            TagGuiTests.key(m.Fig, "delete", {'control'});
            a = TagGuiTests.alerts();
            tc.assertNumElements(a, 1);
            tc.verifyEqual(a.Title, "Retract");
            tc.verifySubstring(a.Message, "Only events and artifacts can be retracted");
            tc.dismissAlertDialog(m.Fig);
        end

        function tableRefreshesAfterAnEdit(tc)
            % Section 9: after an edit in the editor the main table is re-queried.
            w = tc.Fx.makeWorld("gui-refresh", 1);
            aid = w.ArtifactIds(1);
            tc.Fx.Db.setTag("artifact", aid, "stage:raw");
            m = tc.mainParts();
            tc.chooseTab("artifacts");
            tc.type(m.TagField, "stage:raw");
            tc.assertTrue(ismember(aid, LabScratchDb.column(m.Tables.artifacts.Data, "artifact_id")));
            tc.selectRow("artifacts", aid);
            tc.withEditor(@() TagGuiTests.key(m.Fig, "t", {'control'}, char(20)), @(ed, obs) local_set(tc, ed));
            tc.verifyEqual(tc.currentTags("artifact", aid), "stage:sorted");
            tc.verifyFalse(ismember(aid, LabScratchDb.column(m.Tables.artifacts.Data, "artifact_id")), ...
                "the filtered table no longer shows the row");

            function local_set(tc, ed)
                tc.chooseIn(ed.Ns, "stage");
                tc.chooseIn(ed.Value, "sorted");
                tc.pressOn(ed.Set);
                tc.pressOn(ed.Close);
            end
        end
    end

    % =====================================================================
    % Browse filters and columns (not tag-specific; they share this fixture)
    % =====================================================================
    methods (Test)
        function quickSearchMatchesWildcardCharactersLiterally(tc)
            % "%" and "_" typed in the quick subject search are ordinary
            % characters, not LIKE wildcards: "%" used to match every row.
            tc.Fx.makeWorld("gui-like", 0);
            m = tc.mainParts();
            tc.chooseTab("subjects");
            tc.press(m.Clear);
            ids = LabScratchDb.column(m.Tables.subjects.Data, "subject_id");
            tc.assertNotEmpty(ids, "the subjects tab lists this test's subject");
            q = findall(m.Fig, "Type", "uieditfield", "Placeholder", "subject_id contains…");
            tc.assertNumElements(q, 1);
            for ch = ["%", "_"]
                tc.type(q, ch);
                tc.verifyEmpty(TagGuiTests.alerts(), "no alert for '" + ch + "'");
                got = LabScratchDb.column(m.Tables.subjects.Data, "subject_id");
                tc.verifyEqual(sort(got), sort(ids(contains(ids, ch))), ...
                    "'" + ch + "' lists exactly the ids that contain it");
            end
        end

        function subjectsTabShowsProjectBadges(tc)
            % Each project_id cell of the Subjects tab shows its project's
            % badge: an icon file holding exactly the text lab.project_badge
            % stores (the app never draws one).
            w = tc.Fx.makeWorld("gui-badge", 0);
            m = tc.mainParts();
            tc.chooseTab("subjects");
            tc.press(m.Clear);
            tbl = m.Tables.subjects;
            T = tbl.Data;
            r = find(string(T.subject_id) == w.SubjectId, 1);
            tc.assertNotEmpty(r, "this test's subject is listed");
            col = find(string(T.Properties.VariableNames) == "project_id", 1);
            sc = tbl.StyleConfigurations;
            icon = "";
            for i = 1:height(sc)
                if string(sc.Target(i)) == "cell" && ismember([r col], sc.TargetIndex{i}, "rows")
                    ic = sc.Style(i).Icon;
                    if (ischar(ic) || isstring(ic)) && strlength(string(ic)) > 0
                        icon = string(ic);
                    end
                end
            end
            tc.assertNotEqual(icon, "", "the subject's project cell has an icon");
            stored = string(tc.Fx.scalar("SELECT svg FROM lab.project_badge WHERE project_id = " + ...
                LabScratchDb.quote(w.ProjectId) + "::uuid"));
            fid = fopen(icon, "r");
            tc.assertGreaterThan(fid, 0, "the icon file can be read");
            bytes = fread(fid, Inf, "uint8=>uint8")';
            fclose(fid);
            tc.verifyEqual(bytes, unicode2native(char(stored), "UTF-8"), ...
                "the icon is the stored badge, byte for byte");
        end

        function exactDateFilterCoversTheWholeDay(tc)
            % Exact on a timestamp column with a bare date (yyyy-MM-dd)
            % keeps the events of that day; it used to match midnight only.
            w = tc.Fx.makeWorld("gui-date", 0);
            m = tc.mainParts();
            tc.chooseTab("events");
            tc.press(m.Clear);
            T = m.Tables.events.Data;
            r = find(string(T.event_id) == w.EventId, 1);
            tc.assertNotEmpty(r, "this test's event is listed");
            tc.assumeTrue(isdatetime(T.occurred_at), "occurred_at is not read as a datetime");
            day = string(T.occurred_at(r), "yyyy-MM-dd");

            % One filter row: its column and mode dropdowns and value field
            % share a parent.
            val = findall(m.Fig, "Type", "uieditfield", "Placeholder", "value");
            tc.assertNotEmpty(val);
            val = val(1);
            dds = findall(val.Parent, "Type", "uidropdown");
            isMode = arrayfun(@(d) any(strcmp(d.Items, 'Exact')), dds);
            tc.assertEqual(nnz(isMode), 1);
            tc.choose(dds(~isMode), "occurred_at");
            tc.choose(dds(isMode), "Exact");
            tc.type(val, day);

            tc.verifyEmpty(TagGuiTests.alerts());
            got = LabScratchDb.column(m.Tables.events.Data, "event_id");
            tc.verifyTrue(ismember(w.EventId, got), ...
                "Exact " + day + " lists the event that occurred that day");
            shown = m.Tables.events.Data.occurred_at;
            tc.verifyTrue(all(string(shown, "yyyy-MM-dd") == day), ...
                "and only events of that day");
        end

        function eventsTabShowsRecordedLoginNextToRecordedBy(tc)
            % The database login that inserted an event (recorded_login,
            % pre-launch schema version 4) is shown right after recorded_by.
            tc.Fx.makeWorld("gui-login", 0);
            m = tc.mainParts();
            tc.chooseTab("events");
            tc.press(m.Clear);
            vars = string(m.Tables.events.Data.Properties.VariableNames);
            i = find(vars == "recorded_by", 1);
            tc.assertNotEmpty(i, "the events table has a recorded_by column");
            tc.assertGreaterThan(numel(vars), i);
            tc.verifyEqual(vars(i + 1), "recorded_login");
        end
    end

    % =====================================================================
    % Typed numbers and the variables editor
    % =====================================================================
    methods (Test)
        function typedNumbersNeverPassACommaOn(tc)
            % CarasLabDBApp.parseNumber is the one reading of a number typed
            % into the app (forms, variables, the husbandry table): plain
            % decimal notation, and text with a comma is refused rather than
            % handed to str2double, which would read "71,9" as 719.
            [v, err] = CarasLabDBApp.parseNumber("71.9");
            tc.verifyEqual(v, 71.9);
            tc.verifyEqual(err, "");
            [v, err] = CarasLabDBApp.parseNumber("  1.5e3 ");
            tc.verifyEqual(v, 1500);
            tc.verifyEqual(err, "");
            [v, err] = CarasLabDBApp.parseNumber("");
            tc.verifyTrue(isnan(v));
            tc.verifyEqual(err, "", "blank means 'not provided', which is not an error");
            for bad = ["71,9", "1,000", "3i", "inf", "nan", "1d3", "12 g", "0x10"]
                [v, err] = CarasLabDBApp.parseNumber(bad);
                tc.verifyTrue(isnan(v), bad);
                tc.verifyGreaterThan(strlength(err), 0, bad);
            end
            [~, err] = CarasLabDBApp.parseNumber("71,9");
            tc.verifySubstring(err, "comma");
        end

        function weightsAreBandedExactlyAsOnTheFormsPage(tc)
            % CarasLabDBApp.weightBand is the 85/80 rule of the forms
            % page's subject card (forms.md §2.3), which the daily
            % husbandry table colours by: orange below 85% of the
            % baseline, red at 80% or lower, compared as decimals. The
            % expected values are the forms page's own (forms.js).
            cases = [ ...
                "59.5",       "70.0",  "ok",       "85.0"; ...      % exactly 85%: not below
                "59.49",      "70.0",  "low",      "84.99"; ...     % never 85.0 beside "below 85%"
                "56.01",      "70",    "low",      "80.01"; ...
                "56",         "70.0",  "critical", "80.0"; ...      % exactly 80%: red
                "56.328",     "70.41", "critical", "80.0"; ...      % exactly 80%, though 100*56.328 > 80*70.41 as doubles
                "59.4999999", "70.0",  "low",      "84.9999999"; ...
                "56.0000001", "70.0",  "low",      "80.0000001"; ...
                "62",         "70.0",  "ok",       "88.6"; ...
                "1.5e3",      "2000",  "critical", "75.0"];
            for i = 1:size(cases, 1)
                what = cases(i, 1) + " of " + cases(i, 2);
                [band, pct] = CarasLabDBApp.weightBand(cases(i, 1), cases(i, 2));
                tc.verifyEqual(band, cases(i, 3), what);
                tc.verifyEqual(pct, cases(i, 4), what);
            end
            for bad = ["", "abc", "71,9"]
                [band, pct] = CarasLabDBApp.weightBand(bad, "70");
                tc.verifyEqual([band, pct], ["", ""], "weight '" + bad + "'");
            end
            [band, pct] = CarasLabDBApp.weightBand("50", "0");
            tc.verifyEqual([band, pct], ["", ""], "a baseline of 0 compares nothing");
        end

        function typedTimesAreTheClockTimeOfThePickedDay(tc)
            % CarasLabDBApp.wallClockTime is the "when" of the file-
            % disposition and find-files dialogs: HH:mm typed for a picked
            % day is that clock time on that day, also on a day the clocks
            % change (time elapsed since midnight would be an hour off
            % then), whether the picker's day is zoned or not.
            zone = "America/New_York";
            zoned = @(text, z) datetime(text, "InputFormat", "yyyy-MM-dd HH:mm", "TimeZone", z);
            for d = ["2026-11-01", "2026-03-08", "2026-07-15"]  % clocks back, forward, neither
                want = zoned(d + " 14:05", zone);
                picked = {datetime(d, "InputFormat", "yyyy-MM-dd"), zoned(d + " 00:00", zone), ...
                    zoned(d + " 23:30", zone)};
                for k = 1:numel(picked)
                    what = d + ", picked day " + k;
                    t = CarasLabDBApp.wallClockTime(picked{k}, 14, 5, TimeZone=zone);
                    tc.verifyTrue(t == want, what + ": " + string(t, "yyyy-MM-dd HH:mm xxx"));
                    tc.verifyEqual(string(t, "yyyy-MM-dd HH:mm"), d + " 14:05", what);
                    tc.verifyEqual(string(t.TimeZone), zone, what);
                end
            end
            t = CarasLabDBApp.wallClockTime(datetime(2026, 11, 1), 0, 59);
            tc.verifyEqual(string(t.TimeZone), string(datetime("now", "TimeZone", "local").TimeZone), ...
                "this computer's zone by default");
            tc.verifyEqual(string(t, "yyyy-MM-dd HH:mm"), "2026-11-01 00:59");
        end

        function variablesEditorWritesOnlyOnSave(tc)
            % Ctrl+L opens the variables editor for the selected row. It
            % lists the row's variables; selecting one shows its current
            % value; typing writes nothing; a number with a comma is
            % refused; Save writes the value; saving the value the row
            % already has writes nothing; Esc closes.
            db = tc.Fx.Db;
            w = tc.Fx.makeWorld("gui-vars", 0);
            db.setVariable("subject", w.SubjectId, "gui probe depth", 1200, Units="um");
            m = tc.mainParts();
            tc.chooseTab("subjects");
            tc.press(m.Clear);                  % re-query: the subject was added after the app opened
            tc.selectRow("subjects", w.SubjectId);
            obs = tc.withWindow("Variables ", ...
                @() TagGuiTests.key(tc.App.Fig, "l", {'control'}, char(12)), ...
                @(f, obs) local_steps(tc, f, obs));

            tc.verifySubstring(obs("name"), "subject " + w.SubjectId);
            tc.verifyTrue(ismember("gui probe depth", obs("listed")), "lists the row's variables");
            tc.verifyEqual(obs("prefilled"), "1200", "selecting a row shows its current value");
            tc.verifyEqual(obs("afterTyping"), 1200, "typing a value writes nothing");
            tc.verifySubstring(obs("commaAlert"), "comma");
            tc.verifyEqual(obs("afterComma"), 1200, "a number with a comma is refused, not parsed");
            tc.verifyEqual(obs("afterSave"), 1300.5);
            tc.verifyEqual(obs("rowsAfterSameValue"), obs("rowsAfterSave"), ...
                "saving the value the row already has writes nothing");
            tc.verifyTrue(obs("escResumed"), "Esc closes the editor");

            function local_steps(tc, f, obs)
                value = @() TagGuiTests.variableValue(db, "subject", w.SubjectId, "gui probe depth");
                logRows = @() height(db.getVariables("subject", w.SubjectId, History=true));
                obs("name") = string(f.Name);
                list = findall(f, "Type", "uitable");
                names = reshape(string(list.Data.Name), [], 1);
                obs("listed") = names;
                tc.chooseIn(list, [find(names == "gui probe depth", 1), 1]);
                box = findall(f, "Type", "uieditfield", "Placeholder", "value");
                saveBtn = findall(f, "Type", "uibutton", "Text", "Save");
                obs("prefilled") = string(box.Value);
                tc.typeIn(box, "1300,5");
                obs("afterTyping") = value();
                setappdata(groot, "TagGuiTests_alerts", []);
                tc.pressOn(saveBtn);
                a = TagGuiTests.alerts();
                obs("commaAlert") = strjoin([a.Message], newline);
                tc.dismissAlert(f);
                obs("afterComma") = value();
                tc.typeIn(box, "1300.5");
                tc.pressOn(saveBtn);
                obs("afterSave") = value();
                obs("rowsAfterSave") = logRows();
                tc.pressOn(saveBtn);              % the box now shows the saved value
                tc.dismissAlert(f);       % "... is already ...: nothing was written"
                obs("rowsAfterSameValue") = logRows();
                TagGuiTests.key(f, "escape", {});
                obs("escResumed") = TagGuiTests.resumed(f);
            end
        end

        function variablesHistoryShowsTheValuesAsStored(tc)
            % History in the variables editor lists every value as the text
            % stored, as the current values are listed: 1.50 (as a form
            % entry stores it) is 1.50 there, never 1.5.
            db = tc.Fx.Db;
            w = tc.Fx.makeWorld("gui-varlog", 0);
            name = "gui exact " + tc.Fx.next();
            db.setVariable("subject", w.SubjectId, name, 2, Units="g");
            db.runCommand("DO $d$ BEGIN PERFORM lab.fn_set_variable('subject', " + ...
                LabScratchDb.quote(w.SubjectId) + ", " + LabScratchDb.quote(name) + ...
                ", p_number => 1.50); END $d$");
            obs = tc.withWindow("Variables ", @() tc.App.showVariableEditor("subject", w.SubjectId), ...
                @(f, obs) local_steps(f, obs));
            tc.verifyEqual(obs("current"), "1.50 g", "the current value, as stored");
            tc.verifyEqual(obs("history"), ["2 g"; "1.50 g"], "the log, oldest first, as stored");

            function local_steps(f, obs)
                list = findall(f, "Type", "uitable");
                D = list.Data;
                obs("current") = string(D.Value(string(D.Name) == name));
                box = findall(f, "Type", "uicheckbox", "Text", "History");
                mark = TagGuiTests.track(box, "ValueChangedFcn");
                tc.press(box);
                TagGuiTests.await(mark, @() logical(box.Value), "ticking History");
                D = list.Data;
                obs("history") = reshape(string(D.Value(string(D.Name) == name)), [], 1);
                TagGuiTests.key(f, "escape", {});
            end
        end
    end

    % =====================================================================
    % Scan directories (the NAS directories searched for new files)
    % =====================================================================
    methods (Test)
        function scanDirectoriesAreReadOnlyForAMember(tc)
            % Ctrl+Shift+D opens the dialog (Ctrl+D stays Edit / Supersede),
            % the toolbar has its button and Ctrl+? lists it. For a member
            % of lab_rw every control that writes is disabled and the top
            % line says the list is read-only for this login.
            m = tc.mainParts();
            tc.verifyNumElements(findall(m.Fig, "Type", "uibutton", "Text", "Scan directories…"), 1);
            obs = tc.withWindow("Scan directories", ...
                @() TagGuiTests.key(m.Fig, "d", {'control', 'shift'}, char(4)), ...
                @(f, obs) local_look(tc, f, obs));

            tc.verifySubstring(obs("notice"), "read-only for this login (" + LabScratchDb.RwRole + ")");
            tc.verifyGreaterThan(obs("nWriters"), 10, "the form's controls were found");
            tc.verifyEmpty(obs("enabled"), "no control that writes is enabled for a member");
            for col = ["Root", "Path", "Layout", "Mode", "Every", "Hours", "Last run", "Next due", ...
                    "Pending", "Held", "State"]
                tc.verifyTrue(ismember(col, obs("columns")), "the list has a column " + col);
            end
            tc.verifySubstring(obs("help"), "Ctrl+S ");
            tc.verifySubstring(obs("help"), "Ctrl+N ");
            tc.verifyTrue(obs("escResumed"), "Esc closes the dialog");

            setappdata(groot, "TagGuiTests_alerts", []);
            TagGuiTests.key(m.Fig, "slash", {'control'}, '?');
            a = TagGuiTests.alerts();
            tc.assertNumElements(a, 1);
            tc.verifySubstring(a.Message, "Ctrl+Shift+D ");
            tc.verifySubstring(a.Message, "Ctrl+D ");
            tc.dismissAlertDialog(m.Fig);

            function local_look(tc, f, obs)
                notice = findall(f, "Tag", "scan:notice");
                obs("notice") = string(notice.Text);
                panel = findall(f, "Tag", "scan:edit");
                on = strings(1, 0);
                n = 0;
                for type = ["uieditfield", "uidropdown", "uibutton"]
                    for h = reshape(findall(panel, "Type", type), 1, [])
                        n = n + 1;
                        if logical(h.Enable)
                            on(end+1) = string(h.Tag); %#ok<AGROW>
                        end
                    end
                end
                obs("enabled") = on;
                obs("nWriters") = n;
                list = findall(f, "Tag", "scan:list");
                obs("columns") = string(list.Data.Properties.VariableNames);
                setappdata(groot, "TagGuiTests_alerts", []);
                TagGuiTests.key(f, "slash", {'control'}, '?');
                shown = TagGuiTests.alerts();
                obs("help") = strjoin([strings(1, 0), shown.Message], newline);
                tc.dismissAlert(f);
                setappdata(groot, "TagGuiTests_alerts", []);
                TagGuiTests.key(f, "escape", {});
                obs("escResumed") = TagGuiTests.resumed(f);
            end
        end

        function ownerAddsAndEditsAScanDirectory(tc)
            % On the owner's connection the form adds a directory (Save),
            % which is then listed and selected; an edit is saved with
            % Ctrl+S; a window that is not HH:mm is refused under the form
            % and writes nothing. The database holds the values typed, and
            % row_history the one edit.
            fx = tc.Fx;
            adm = fx.Admin;
            delete(tc.App);
            tc.App = CarasLabDBApp(adm);
            base = "scan/gui-" + fx.next();
            dirPath = base + "/epsych";
            tc.addTeardown(@() ScanDirectoryTests.switchOff(adm, base));
            rootLabel = "mtest-root (" + string(fx.RootId) + ")";
            btn = findall(tc.App.Fig, "Type", "uibutton", "Text", "Scan directories…");
            tc.assertNumElements(btn, 1);
            obs = tc.withWindow("Scan directories", @() tc.press(btn), ...
                @(f, obs) local_steps(tc, f, obs));

            tc.verifyFalse(contains(obs("notice"), "read-only"), "the owner may edit: " + obs("notice"));
            tc.verifySubstring(obs("afterAdd"), "Added directory");
            tc.verifyEqual(obs("selectedAfterAdd"), dirPath, "the new directory is listed and selected");
            tc.verifyEqual(obs("formAfterAdd"), dirPath, "and loaded into the form");
            tc.verifySubstring(obs("afterEdit"), "Saved directory");
            tc.verifyEqual(obs("selectedAfterEdit"), dirPath, "saving keeps the selection");
            tc.verifySubstring(obs("badMessage"), "HH:mm");
            tc.verifySubstring(obs("badMessage"), "Nothing was written");
            tc.verifyEqual(obs("historyAfterBad"), obs("historyAfterEdit"), "the invalid window wrote nothing");
            tc.verifyTrue(obs("escResumed"), "Esc closes the dialog");

            T = adm.getScanDirectories(StorageRootId=fx.RootId);
            r = find(LabScratchDb.column(T, "relative_path") == dirPath);
            tc.assertNumElements(r, 1, "one directory at " + dirPath);
            row = T(r, :);
            col = @(name) LabScratchDb.column(row, name);
            tc.verifyEqual(col("layout"), "epsych");
            tc.verifyEqual(col("mode"), "register");
            tc.verifyEqual(double(row.scan_interval_min), 30, "30 minutes, as edited");
            tc.verifyEqual(col("window_start_text"), "01:00");
            tc.verifyEqual(col("window_end_text"), "05:00");
            tc.verifyEqual(double(row.min_age_min), 1440, "24 hours, the form's default");
            tc.verifyEqual(col("rig"), "rig G");
            tc.verifyEqual(col("time_zone"), "America/New_York");
            tc.verifyEqual(col("notes"), "edited");
            tc.verifyEqual(fx.rowHistoryCount("scan_directory", "scan_directory_id", ...
                string(double(row.scan_directory_id))), 1, "one edit after the insert");

            function local_steps(tc, f, obs)
                c = @(tag) findall(f, "Tag", tag);
                list = c("scan:list");
                message = c("scan:message");
                notice = c("scan:notice");
                pathBox = c("scan:path");
                obs("notice") = string(notice.Text);
                tc.pressOn(c("scan:new"));
                tc.chooseIn(c("scan:root"), rootLabel);
                tc.typeIn(c("scan:path"), dirPath);
                tc.chooseIn(c("scan:layout"), "epsych (EPsych behavior files)");
                tc.typeIn(c("scan:interval"), "6");
                tc.chooseIn(c("scan:intervalUnit"), "hours");
                tc.typeIn(c("scan:start"), "01:00");
                tc.typeIn(c("scan:end"), "05:00");
                tc.typeIn(c("scan:rig"), "rig G");
                tc.typeIn(c("scan:tz"), "America/New_York");
                tc.typeIn(c("scan:notes"), "added in the GUI test");
                tc.pressOn(c("scan:save"));
                obs("afterAdd") = string(message.Text);
                obs("selectedAfterAdd") = local_selectedPath(list);
                obs("formAfterAdd") = string(pathBox.Value);

                tc.typeIn(c("scan:interval"), "30");
                tc.chooseIn(c("scan:intervalUnit"), "minutes");
                tc.chooseIn(c("scan:mode"), "register");
                tc.typeIn(c("scan:notes"), "edited");
                TagGuiTests.key(f, "s", {'control'}, char(19));
                TagGuiTests.quiet(f);
                obs("afterEdit") = string(message.Text);
                obs("selectedAfterEdit") = local_selectedPath(list);
                id = local_selectedId(list);
                obs("historyAfterEdit") = tc.Fx.rowHistoryCount("scan_directory", ...
                    "scan_directory_id", id);

                tc.typeIn(c("scan:start"), "25:00");
                tc.pressOn(c("scan:save"));
                obs("badMessage") = string(message.Text);
                obs("historyAfterBad") = tc.Fx.rowHistoryCount("scan_directory", ...
                    "scan_directory_id", id);
                tc.typeIn(c("scan:start"), "01:00");      % back as saved: nothing unsaved
                setappdata(groot, "TagGuiTests_confirmAnswer", "Discard");
                TagGuiTests.key(f, "escape", {});
                setappdata(groot, "TagGuiTests_confirmAnswer", []);
                obs("escResumed") = TagGuiTests.resumed(f);
            end

            function p = local_selectedPath(list)
                p = "";
                sel = list.Selection;
                if ~isempty(sel) && istable(list.Data) && sel(1) <= height(list.Data)
                    p = string(list.Data.Path(sel(1)));
                end
            end

            function id = local_selectedId(list)
                id = "";
                sel = list.Selection;
                if ~isempty(sel) && istable(list.Data) && sel(1) <= height(list.Data)
                    id = string(list.Data.Id(sel(1)));
                end
            end
        end

        function savingAnEditSendsOnlyTheEditedColumns(tc)
            % The form reads its text trimmed, so a stored rig and note
            % with spaces around them differ from what it reads. A save
            % that changes the mode sends the mode only: the rig and the
            % note stay as they were stored, not trimmed.
            fx = tc.Fx;
            adm = fx.Admin;
            delete(tc.App);
            tc.App = CarasLabDBApp(adm);
            base = "scan/gui-" + fx.next();
            tc.addTeardown(@() ScanDirectoryTests.switchOff(adm, base));
            rig = " rig H ";
            notes = "  kept as it was typed ";
            id = adm.addScanDirectory(StorageRootId=fx.RootId, RelativePath=base + "/epsych", ...
                Layout="epsych", TimeZone="America/New_York", ScanIntervalMin=60, ...
                Rig=rig, Notes=notes);
            obs = tc.withWindow("Scan directories", ...
                @() TagGuiTests.key(tc.App.Fig, "d", {'control', 'shift'}, char(4)), ...
                @(f, obs) local_steps(f, obs));

            tc.verifyEqual(obs("rigShown"), rig, "the form shows the rig as stored");
            tc.verifySubstring(obs("message"), "Saved directory " + string(id));
            T = adm.runQuery("SELECT mode, rig, notes FROM lab.scan_directory " + ...
                "WHERE scan_directory_id = " + string(id));
            tc.verifyEqual(LabScratchDb.column(T, "mode"), "register", "the edit was saved");
            tc.verifyEqual(LabScratchDb.column(T, "rig"), rig, "the rig nobody edited is as stored");
            tc.verifyEqual(LabScratchDb.column(T, "notes"), notes, "so is the note");

            function local_steps(f, obs)
                c = @(tag) findall(f, "Tag", tag);
                list = c("scan:list");
                r = find(string(list.Data.Id) == string(id), 1);
                tc.chooseIn(list, [r 1]);
                obs("rigShown") = string(c("scan:rig").Value);
                tc.chooseIn(c("scan:mode"), "register");
                tc.pressOn(c("scan:save"));
                obs("message") = string(c("scan:message").Text);
                TagGuiTests.key(f, "escape", {});
            end
        end
    end

    % =====================================================================
    % Projects tab and the project editor
    % =====================================================================
    methods (Test)
        function projectEditorAddsAProjectWithPeopleAndLinks(tc)
            % Ctrl+Shift+P opens the project editor on a new project. Typing
            % writes nothing; Save details adds the project and the window
            % stays open for its people and links. Set adds a person and
            % changes a role (the change is confirmed); Save link adds a
            % link, refuses one that is no link, and saves an edit after a
            % confirmation; Remove asks first. Closing with details typed
            % but not saved asks, and "Go back" keeps the window.
            db = tc.Fx.Db;
            name = "gui project " + tc.Fx.next();
            me = db.CurrentPersonId;
            myName = string(db.getPersons(PersonId=me).full_name);
            sheet = "https://docs.google.com/spreadsheets/d/gui" + tc.Fx.next();
            m = tc.mainParts();
            projectOf = @() db.getProjects(Name=name);

            obs = tc.withWindow("Project ", ...
                @() TagGuiTests.key(m.Fig, "p", {'control', 'shift'}, char(16)), ...
                @(f, obs) local_add(tc, f, obs));

            tc.verifyEqual(obs("nameAtStart"), "Project · new");
            tc.verifyFalse(obs("listsOnAtStart"), "people and links wait for the project to exist");
            tc.verifyEqual(obs("rowsAfterTyping"), 0, "typing the details writes nothing");
            tc.verifyEqual(obs("nameAfterAdd"), "Project · " + name);
            tc.verifyTrue(obs("listsOnAfterAdd"));
            tc.verifyEqual(obs("protocolAfterAdd"), "R-JAN-25-03");
            tc.verifyEqual(obs("roleAfterAdd"), "experimenter");
            tc.verifySubstring(obs("roleConfirm"), 'Role:  "experimenter"  →  "lead"');
            tc.verifyEqual(obs("roleAfterChange"), "lead");
            tc.verifySubstring(obs("statusSameRole"), "nothing was written");
            tc.verifyEqual(obs("linkAfterAdd"), ["Surgery log", "google_sheet", sheet], ...
                "a pasted Google Sheets link is stored as one");
            tc.verifySubstring(obs("badLinkAlert"), "A link starts with its scheme");
            tc.verifyEqual(obs("linksAfterBad"), 1, "a location that is no link is refused");
            tc.verifyEqual(obs("loadedTitle"), "Surgery log", "selecting a link puts it into the boxes");
            tc.verifySubstring(obs("linkConfirm"), 'Title:  "Surgery log"  →  "Surgery log 2026"');
            tc.verifyEqual(obs("linkAfterEdit"), "Surgery log 2026");
            tc.verifySubstring(obs("removeConfirm"), "Surgery log 2026");
            tc.verifyEqual(obs("linksAfterRemove"), 0);
            tc.verifySubstring(obs("detailsConfirm"), 'Notes:  (empty)  →  "renewal due in January"');
            tc.verifyEqual(obs("notesAfterSave"), "renewal due in January");
            tc.verifyTrue(obs("stayedOpen"), "'Go back' keeps the window and what was typed");
            tc.verifyTrue(obs("closed"));

            P = projectOf();
            tc.assertEqual(height(P), 1);
            pid = string(P.project_id);
            tc.verifyEqual(string(P.protocol_ids), "R-JAN-25-03", ...
                "the protocol typed last was discarded with 'Close anyway'");
            removed = db.runQuery("SELECT count(*) AS n FROM lab.row_history WHERE operation = 'DELETE' " + ...
                "AND table_name = 'project_artifact' AND old_row ->> 'project_id' = '" + pid + "'");
            tc.verifyEqual(double(removed.n), 1, "the removed link is kept in row_history");

            % The Projects tab lists it; Edit (Ctrl+D) opens the same editor on it.
            tc.chooseTab("projects");
            tc.selectRow("projects", pid);
            obs = tc.withWindow("Project ", ...
                @() TagGuiTests.key(m.Fig, "d", {'control'}, char(4)), ...
                @(f, obs) local_edit(f, obs));
            tc.verifyEqual(obs("name"), "Project · " + name);
            tc.verifyEqual(obs("shownName"), name);
            tc.verifyEqual(obs("shownNotes"), "renewal due in January");
            tc.verifyEqual(obs("people"), myName);
            tc.verifyEqual(obs("roles"), "lead");

            function local_add(tc, f, obs)
                p = TagGuiTests.projectParts(f);
                rows = @() height(projectOf());
                obs("nameAtStart") = string(f.Name);
                obs("listsOnAtStart") = logical(p.Set.Enable);
                tc.typeIn(p.Name, name);
                tc.typeIn(p.Protocol, "R-JAN-25-03");
                obs("rowsAfterTyping") = rows();
                tc.pressOn(p.SaveDetails);
                P1 = projectOf();
                obs("nameAfterAdd") = string(f.Name);
                obs("listsOnAfterAdd") = logical(p.Set.Enable);
                obs("protocolAfterAdd") = string(P1.protocol_ids);
                id = string(P1.project_id);
                roleOf = @() string(db.getProjectMembers(ProjectId=id).role);
                links = @() db.getProjectArtifacts(ProjectId=id);

                % People: add, change the role (confirmed), the same role again.
                tc.chooseIn(p.Person, myName);
                tc.typeIn(p.Role, "experimenter");
                tc.pressOn(p.Set);
                obs("roleAfterAdd") = roleOf();
                tc.typeIn(p.Role, "lead");
                setappdata(groot, "TagGuiTests_confirms", []);
                setappdata(groot, "TagGuiTests_confirmAnswer", 'Save');
                tc.pressOn(p.Set);
                obs("roleConfirm") = TagGuiTests.lastConfirm();
                obs("roleAfterChange") = roleOf();
                tc.pressOn(p.Set);
                obs("statusSameRole") = string(p.Status.Text);

                % Links: add, refuse, edit (confirmed), remove (confirmed).
                tc.typeIn(p.Title, "Surgery log");
                tc.typeIn(p.Where, sheet);
                tc.pressOn(p.SaveLink);
                L = links();
                obs("linkAfterAdd") = [string(L.title), string(L.kind), string(L.uri)];
                tc.typeIn(p.Title, "Not a link");
                tc.typeIn(p.Where, "docs.google.com/x");
                setappdata(groot, "TagGuiTests_alerts", []);
                tc.pressOn(p.SaveLink);
                a = TagGuiTests.alerts();
                obs("badLinkAlert") = strjoin([a.Message], newline);
                tc.dismissAlert(f);
                obs("linksAfterBad") = height(links());
                tc.chooseIn(p.Links, [1 1]);
                obs("loadedTitle") = string(p.Title.Value);
                tc.typeIn(p.Title, "Surgery log 2026");
                setappdata(groot, "TagGuiTests_confirms", []);
                tc.pressOn(p.SaveLink);
                obs("linkConfirm") = TagGuiTests.lastConfirm();
                obs("linkAfterEdit") = string(links().title);
                tc.chooseIn(p.Links, [1 1]);
                setappdata(groot, "TagGuiTests_confirms", []);
                setappdata(groot, "TagGuiTests_confirmAnswer", 'Remove');
                tc.pressOn(p.RemoveLink);
                obs("removeConfirm") = TagGuiTests.lastConfirm();
                obs("linksAfterRemove") = height(links());

                % Details: an edit is confirmed (Ctrl+S); unsaved typing is asked about.
                tc.typeIn(p.Notes, "renewal due in January");
                setappdata(groot, "TagGuiTests_confirms", []);
                setappdata(groot, "TagGuiTests_confirmAnswer", 'Save');
                TagGuiTests.key(f, "s", {'control'}, char(19));
                obs("detailsConfirm") = TagGuiTests.lastConfirm();
                obs("notesAfterSave") = string(projectOf().notes);
                tc.typeIn(p.Protocol, "R-JAN-28-01");
                setappdata(groot, "TagGuiTests_confirmAnswer", 'Go back');
                TagGuiTests.key(f, "escape", {});
                obs("stayedOpen") = ~TagGuiTests.resumed(f) && string(p.Protocol.Value) == "R-JAN-28-01";
                setappdata(groot, "TagGuiTests_confirmAnswer", 'Close anyway');
                TagGuiTests.key(f, "escape", {});
                obs("closed") = TagGuiTests.resumed(f);
                setappdata(groot, "TagGuiTests_confirmAnswer", []);
            end

            function local_edit(f, obs)
                p = TagGuiTests.projectParts(f);
                obs("name") = string(f.Name);
                obs("shownName") = string(p.Name.Value);
                obs("shownNotes") = strjoin(string(p.Notes.Value), newline);
                obs("people") = reshape(string(p.People.Data.Person), 1, []);
                obs("roles") = reshape(string(p.People.Data.Role), 1, []);
                TagGuiTests.key(f, "escape", {});
            end
        end

        function aLinkStoredWithoutASchemeCanStillBeCorrected(tc)
            % A link stored through the API with a location that has no
            % scheme can have its title corrected in the editor: the scheme
            % is asked of a link added or whose location or kind changes.
            db = tc.Fx.Db;
            w = tc.Fx.makeWorld("gui-schemeless", 0);
            db.addProjectArtifact(ProjectId=w.ProjectId, Title="Old title", Kind="url", ...
                Uri="docs.google.com/x");
            m = tc.mainParts();
            tc.chooseTab("projects");
            tc.selectRow("projects", w.ProjectId);
            obs = tc.withWindow("Project ", ...
                @() TagGuiTests.key(m.Fig, "d", {'control'}, char(4)), ...
                @(f, obs) local_fix(tc, f, obs));
            tc.verifyEqual(obs("titleAfter"), "New title", "the title was corrected");
            tc.verifyEqual(obs("uriAfter"), "docs.google.com/x", "the location was left as stored");

            function local_fix(tc, f, obs)
                p = TagGuiTests.projectParts(f);
                links = @() db.getProjectArtifacts(ProjectId=w.ProjectId);
                tc.chooseIn(p.Links, [1 1]);
                tc.typeIn(p.Title, "New title");
                setappdata(groot, "TagGuiTests_confirms", []);
                setappdata(groot, "TagGuiTests_confirmAnswer", 'Save');
                tc.pressOn(p.SaveLink);
                obs("titleAfter") = string(links().title);
                obs("uriAfter") = string(links().uri);
                setappdata(groot, "TagGuiTests_confirmAnswer", []);
                TagGuiTests.key(f, "escape", {});
            end
        end

        function projectsTabFiltersByTag(tc)
            % The Projects tab is a browse tab like the others: the Tags
            % field gives the rows lab.fn_find_by_tags gives, and the row
            % actions reach the selected project.
            db = tc.Fx.Db;
            w = tc.Fx.makeWorld("gui-proj", 0);
            db.addTag("project", w.ProjectId, "topic:gui_projects");
            m = tc.mainParts();
            tc.chooseTab("projects");
            tc.type(m.TagField, "topic:gui_projects");
            tc.verifyEmpty(TagGuiTests.alerts());
            tc.verifyEqual(LabScratchDb.column(m.Tables.projects.Data, "project_id"), ...
                tc.Fx.findByTagsSql("project", "topic:gui_projects"));
            tc.selectRow("projects", w.ProjectId);
            obs = tc.withEditor(@() tc.press(m.TagsBtn), @(ed, obs) local_name(ed, obs));
            tc.verifyEqual(obs("name"), "Tags · project " + w.ProjectId);

            function local_name(ed, obs)
                obs("name") = string(ed.Fig.Name);
                uiresume(ed.Fig);
            end
        end
    end

    % =====================================================================
    % Helpers
    % =====================================================================
    methods (Access = private)
        function w = guiWorld(tc)
            %GUIWORLD Tagged rows for the filter tests.
            db = tc.Fx.Db;
            x = tc.Fx.makeWorld("gui", 4);
            w.A = x.ArtifactIds;
            db.addTag("artifact", w.A(1), ["stage:raw", "topic:gui"]);
            db.addTag("artifact", w.A(2), ["stage:raw", "qc:fail"]);
            db.addTag("artifact", w.A(3), ["qc:pass", "gui_bare"]);
            db.addTag("event", x.EventId, "qc:pass");
            db.addTag("subject", x.SubjectId, "cohort:a");
            db.addTag("session", x.SessionId, "qc:pass");
        end

        function m = mainParts(tc)
            %MAINPARTS The main window's controls the tests use.
            f = tc.App.Fig;
            m.Fig = f;
            m.TagField = findall(f, "Type", "uieditfield", "Placeholder", "stage:raw -qc:fail topic:*");
            m.Clear = findall(f, "Type", "uibutton", "Text", "Clear");
            m.TagsBtn = findall(f, "Type", "uibutton", "Text", "Tags…");
            root = f.Children(1);
            m.Status = findall(root, "-depth", 1, "Type", "uilabel");
            m.Tables = struct();
            for key = ["projects", "subjects", "sessions", "events", "artifacts"]
                m.Tables.(key) = findall(findall(f, "Type", "uitab", "Tag", key), "Type", "uitable");
            end
        end

        function rep = openReport(tc)
            %OPENREPORT Open the integrity report (not modal) and close it after the test.
            tc.App.showIntegrityReport();
            rep = findall(groot, "Type", "figure", "Tag", "CarasLabDBApp:integrity");
            tc.assertNumElements(rep, 1, "the integrity report opened");
            tc.addTeardown(@() delete(findall(groot, "Type", "figure", "Tag", "CarasLabDBApp:integrity")));
        end

        function chooseTab(tc, key)
            tc.choose(findall(tc.App.Fig, "Type", "uitab", "Tag", key));
        end

        function selectRow(tc, key, id)
            %SELECTROW Select the row with primary key ID on browse tab KEY.
            tc.chooseTab(key);
            m = tc.mainParts();
            t = m.Tables.(key);
            col = t.Data.Properties.VariableNames{1};
            r = find(string(t.Data.(col)) == id, 1);
            tc.assertNotEmpty(r, "row " + id + " is not shown on the " + key + " tab");
            tc.choose(t, [r 1]);
        end

        function tags = currentTags(tc, kind, id)
            tags = sort(LabScratchDb.column(tc.Fx.Db.getEntityTags(kind, id), "tag"));
        end

        function obs = withEditor(tc, openFcn, steps)
            %WITHEDITOR Open the modal tag editor with OPENFCN and run STEPS on it.
            %   OPENFCN returns only when the editor closes (it blocks in
            %   uiwait). A timer finds the editor window and calls
            %   STEPS(ed, obs), where ed holds its controls and obs is a
            %   containers.Map for what the test wants to check afterwards;
            %   the editor is then closed if STEPS left it open. An error
            %   inside STEPS is rethrown here.
            % The timer callback is a static method, not a nested function:
            % a nested one would keep this workspace (and the timers) alive
            % after the test, and a stale driver would then act on the next
            % test's editor.
            obs = containers.Map();
            drive = timer("StartDelay", 0.5, "Period", 0.5, "ExecutionMode", "fixedSpacing", ...
                "TasksToExecute", 120, "TimerFcn", @(t, ~) TagGuiTests.drive(t, steps, obs));
            safety = timer("StartDelay", 90, "TimerFcn", @(~, ~) TagGuiTests.closeEditors());
            start(drive);
            start(safety);
            try
                openFcn();
            catch ME
                TagGuiTests.stopTimers([drive, safety]);
                rethrow(ME);
            end
            TagGuiTests.stopTimers([drive, safety]);
            if isKey(obs, "__error")
                rethrow(obs("__error"));
            end
            tc.assertTrue(isKey(obs, "__ran"), "the tag editor did not open");
        end

        function obs = withWindow(tc, prefix, openFcn, steps)
            %WITHWINDOW WITHEDITOR for another modal window of the app.
            %   The window is found by the start of its name (PREFIX, for
            %   example "Variables "), and STEPS(f, obs) is given the window
            %   itself rather than the tag editor's controls.
            obs = containers.Map();
            drive = timer("StartDelay", 0.5, "Period", 0.5, "ExecutionMode", "fixedSpacing", ...
                "TasksToExecute", 120, ...
                "TimerFcn", @(t, ~) TagGuiTests.driveWindow(t, prefix, steps, obs));
            safety = timer("StartDelay", 90, "TimerFcn", @(~, ~) TagGuiTests.closeWindows(prefix));
            start(drive);
            start(safety);
            try
                openFcn();
            catch ME
                TagGuiTests.stopTimers([drive, safety]);
                TagGuiTests.closeWindows(prefix);
                rethrow(ME);
            end
            TagGuiTests.stopTimers([drive, safety]);
            TagGuiTests.closeWindows(prefix);
            if isKey(obs, "__error")
                rethrow(obs("__error"));
            end
            tc.assertTrue(isKey(obs, "__ran"), "the window '" + prefix + "...' did not open");
        end

        % ------------------------------------------------------------------
        % Gestures for steps that run inside a timer callback (WITHEDITOR,
        % WITHWINDOW). There matlab.uitest does not wait for the app: a
        % gesture returns before the window has delivered it, so the next
        % line would act on the previous state. Each of these performs the
        % gesture and then waits until the app has handled it.
        % ------------------------------------------------------------------
        function typeIn(tc, comp, text)
            %TYPEIN tc.type, then wait until COMP holds TEXT and its callback has returned.
            mark = TagGuiTests.track(comp, "ValueChangedFcn");
            tc.type(comp, text);
            TagGuiTests.await(mark, @() string(comp.Value) == string(text), "typing '" + string(text) + "'");
        end

        function tick(tc, cb)
            %TICK tc.press on a check box that is not ticked, then wait until its callback has returned.
            mark = TagGuiTests.track(cb, "ValueChangedFcn");
            tc.press(cb);
            TagGuiTests.await(mark, @() logical(cb.Value), "ticking '" + string(cb.Text) + "'");
        end

        function pressOn(tc, comp)
            %PRESSON tc.press on a button, then wait until its callback has returned.
            mark = TagGuiTests.track(comp, "ButtonPushedFcn");
            tc.press(comp);
            TagGuiTests.await(mark, [], "pressing '" + string(comp.Text) + "'");
        end

        function chooseIn(tc, comp, item)
            %CHOOSEIN tc.choose on a drop-down or a table, then wait for the choice to arrive.
            if isa(comp, "matlab.ui.control.Table")
                mark = TagGuiTests.track(comp, "CellSelectionCallback");
                tc.choose(comp, item);
                TagGuiTests.await(mark, @() ~isempty(comp.Selection) && comp.Selection(1) == item(1), ...
                    "selecting row " + item(1));
            else
                want = TagGuiTests.itemValue(comp, item);
                mark = TagGuiTests.track(comp, "ValueChangedFcn");
                tc.choose(comp, item);
                TagGuiTests.await(mark, @() string(comp.Value) == want, "choosing '" + string(item) + "'");
            end
        end

        function dismissAlert(tc, fig)
            %DISMISSALERT tc.dismissAlertDialog (fails if no alert is open), then let the window settle.
            tc.dismissAlertDialog(fig);
            TagGuiTests.quiet(fig);
        end

        function endWatchdog(tc, watchdog)
            %ENDWATCHDOG Stop the test's time limit, and fail the test if it was reached.
            if isvalid(watchdog)
                stop(watchdog);
                delete(watchdog);
            end
            if isappdata(groot, "TagGuiTests_timedOut")
                msg = getappdata(groot, "TagGuiTests_timedOut");
                rmappdata(groot, "TagGuiTests_timedOut");
                tc.verifyFail(msg);
            end
        end

        function closeAll(tc)
            TagGuiTests.closeEditors();
            TagGuiTests.closeWindows("Variables ");
            TagGuiTests.closeWindows("Find missing files");
            TagGuiTests.closeWindows("File location");
            TagGuiTests.closeWindows("File disposition");
            TagGuiTests.closeWindows("Scan directories");
            TagGuiTests.closeWindows("Project ");
            setappdata(groot, "TagGuiTests_confirmAnswer", []);
            if ~isempty(tc.App) && isvalid(tc.App)
                delete(tc.App);
            end
        end
    end

    methods (Static, Access = private)
        function drive(t, steps, obs)
            %DRIVE Timer callback of WITHEDITOR: once the editor waits, run STEPS on it.
            f = TagGuiTests.findEditor();
            f = f(arrayfun(@(x) strcmp(get(x, "WaitStatus"), "waiting"), f));
            if isempty(f)
                return      % not open yet, or still being built
            end
            stop(t);
            obs("__ran") = true;
            % Waiting (uiwait) is not the same as drawn: a gesture sent while
            % the window's view is still being made ready waits on it from
            % inside its own dispatch and does not complete (seen on the
            % latest release: GestureNotCompleted on the first choose). Let
            % the window settle first.
            TagGuiTests.quiet(f(1));
            try
                steps(TagGuiTests.editorParts(f(1)), obs);
            catch ME
                obs("__error") = ME;
            end
            TagGuiTests.closeEditors();
        end

        function driveWindow(t, prefix, steps, obs)
            %DRIVEWINDOW Timer callback of WITHWINDOW: once the window waits, run STEPS on it.
            f = TagGuiTests.findWindow(prefix);
            f = f(arrayfun(@(x) strcmp(get(x, "WaitStatus"), "waiting"), f));
            if isempty(f)
                return      % not open yet, or still being built
            end
            stop(t);
            obs("__ran") = true;
            TagGuiTests.quiet(f(1));     % let the view be ready before the first gesture (see DRIVE)
            try
                steps(f(1), obs);
            catch ME
                obs("__error") = ME;
            end
            TagGuiTests.closeWindows(prefix);
        end

        function closeEverything()
            %CLOSEEVERYTHING Timer callback of the time limit: delete every window.
            %   Deleting a window ends whatever waits on it (uiwait, or a
            %   uiconfirm nobody answers); ENDWATCHDOG then fails the test
            %   with the names of the windows that were open.
            figs = reshape(findall(groot, "Type", "figure"), 1, []);
            names = strings(1, 0);
            for f = figs
                state = "";
                try
                    state = " [" + string(get(f, "WaitStatus")) + "]";
                catch
                end
                names(end+1) = "'" + string(f.Name) + "'" + state; %#ok<AGROW>
            end
            msg = "The test was still running after " + TagGuiTests.TimeLimit + ...
                " s. Open windows, now closed: " + strjoin(names, ", ");
            setappdata(groot, "TagGuiTests_timedOut", msg);
            fprintf("%s\n", msg);
            delete(figs);
        end

        function mark = track(comp, prop)
            %TRACK Wrap COMP's callback PROP so that AWAIT can tell when it has run.
            mark = containers.Map();
            orig = comp.(prop);
            mark("comp") = comp;
            mark("prop") = prop;
            mark("orig") = orig;
            comp.(prop) = @(src, evt) TagGuiTests.tracked(mark, orig, src, evt);
        end

        function tracked(mark, orig, src, evt)
            %TRACKED The wrapper installed by TRACK: run the app's callback, note its return.
            mark("called") = true;
            try
                if ~isempty(orig)
                    orig(src, evt);
                end
            catch ME
                mark("returned") = true;
                rethrow(ME);
            end
            mark("returned") = true;
        end

        function await(mark, reached, what)
            %AWAIT Wait until the tracked callback has returned and REACHED() holds.
            %   REACHED may be [] (a button: the callback's return is all
            %   there is to wait for). A gesture that changes nothing fires
            %   no callback; then REACHED holding for a second is enough.
            %   The app's own callback is put back afterwards.
            comp = mark("comp");
            fig = ancestor(comp, "figure");
            t0 = tic;
            heldSince = NaN;
            while true
                drawnow;
                pause(0.05);
                ok = true;
                if ~isempty(reached)
                    try
                        ok = logical(reached());
                    catch
                        ok = false;
                    end
                end
                if ok && isnan(heldSince)
                    heldSince = toc(t0);
                elseif ~ok
                    heldSince = NaN;
                end
                if ok && (isKey(mark, "returned") || ...
                        (~isKey(mark, "called") && ~isempty(reached) && toc(t0) - heldSince > 1))
                    break
                end
                if toc(t0) > TagGuiTests.GestureLimit
                    TagGuiTests.untrack(mark);
                    error("TagGuiTests:gestureNotHandled", ...
                        "The app did not finish handling %s within %d s (callback called: %d, returned: %d, expected state reached: %d).", ...
                        what, TagGuiTests.GestureLimit, isKey(mark, "called"), isKey(mark, "returned"), ok);
                end
            end
            TagGuiTests.untrack(mark);
            TagGuiTests.quiet(fig);
        end

        function untrack(mark)
            comp = mark("comp");
            if isvalid(comp)
                comp.(mark("prop")) = mark("orig");
            end
        end

        function quiet(fig)
            %QUIET Wait until FIG's controls have stopped changing (0.3 s unchanged; 5 s at most).
            last = "";
            same = 0;
            t0 = tic;
            while same < 6 && toc(t0) < 5
                drawnow;
                pause(0.05);
                now = TagGuiTests.fingerprint(fig);
                if now == last
                    same = same + 1;
                else
                    same = 0;
                    last = now;
                end
            end
        end

        function s = fingerprint(fig)
            %FINGERPRINT The visible state of FIG's controls and the alerts shown, as text.
            parts = "alerts=" + numel(TagGuiTests.alerts());
            if ~isempty(fig) && isvalid(fig)
                for h = reshape(findall(fig), 1, [])
                    for prop = ["Value", "Text", "Selection", "Enable"]
                        if isprop(h, prop)
                            try
                                parts(end+1) = prop + "=" + string(jsonencode(h.(prop))); %#ok<AGROW>
                            catch
                                parts(end+1) = prop + "=?"; %#ok<AGROW>
                            end
                        end
                    end
                    if isprop(h, "Data")
                        parts(end+1) = "rows=" + size(h.Data, 1); %#ok<AGROW>
                    end
                end
            end
            s = strjoin(parts, "|");
        end

        function v = itemValue(comp, item)
            %ITEMVALUE The Value a drop-down has once the item labelled ITEM is chosen.
            v = string(item);
            if ~isempty(comp.ItemsData)
                k = find(string(comp.Items) == string(item), 1);
                if ~isempty(k)
                    data = comp.ItemsData;
                    if iscell(data)
                        v = string(data{k});
                    else
                        v = string(data(k));
                    end
                end
            end
        end

        function tf = rowsAbout(D, rel)
            %ROWSABOUT The rows of a find-files result table about the file recorded at REL.
            tf = endsWith(string(D.("Expected at")), ":" + rel);
        end

        function ok = setBack(file)
            %SETBACK Set FILE's modification time two minutes back (its bytes and size stay); true if it took.
            jf = java.io.File(char(file));
            ok = jf.setLastModified(jf.lastModified() - 120000);
        end

        function touchInMidRead(dlg, file, seen)
            %TOUCHINMIDREAD Progress hook: at the second question about Stop of the reading phase, set FILE back.
            if string(dlg.Title) ~= "Find missing files: reading"
                return
            end
            seen("asked") = seen("asked") + 1;
            if seen("asked") == 2
                seen("touched") = TagGuiTests.setBack(file);
            end
        end

        function writeBytes(root, rel, bytes)
            %WRITEBYTES Write BYTES to the file REL ('/' separators) below folder ROOT.
            file = fullfile(root, strjoin(split(rel, "/"), filesep));
            folder = fileparts(file);
            if ~isfolder(folder)
                mkdir(folder);
            end
            fid = fopen(file, "w");
            assert(fid >= 0, "cannot write " + file);
            fwrite(fid, bytes, "uint8");
            fclose(fid);
        end

        function p = projectParts(f)
            %PROJECTPARTS The project editor's controls, found by type and text.
            box = @(hint) findall(f, "Type", "uieditfield", "Placeholder", hint);
            btn = @(txt) findall(f, "Type", "uibutton", "Text", txt);
            p.Name = box("unique project name");
            p.Protocol = box("e.g. R-JAN-25-03, IBC-1187");
            p.Notes = findall(f, "Type", "uitextarea", ...
                "Tooltip", "Anything else worth keeping with the project");
            p.SaveDetails = btn("Save details");
            dds = findall(f, "Type", "uidropdown");
            editable = arrayfun(@(d) logical(d.Editable), dds);
            p.Role = dds(editable);
            fixed = dds(~editable);
            p.Person = fixed(arrayfun(@(d) string(d.Items{1}) == "(choose a person)", fixed));
            p.Set = btn("Set");
            p.Title = box("title, e.g. Surgery log");
            p.Where = box("https://…");
            p.SaveLink = btn("Save link");
            rm = btn("Remove");
            p.RemoveLink = rm(arrayfun(@(b) contains(string(b.Tooltip), "link"), rm));
            tables = findall(f, "Type", "uitable");
            isPeople = arrayfun(@(t) contains(string(t.Parent.Parent.Title), "People"), tables);
            p.People = tables(isPeople);
            p.Links = tables(~isPeople);
            close = btn("Close");
            p.Status = findall(close.Parent, "-depth", 1, "Type", "uilabel");
        end

        function msg = lastConfirm()
            %LASTCONFIRM The text of the confirmation asked last ("" if none was).
            log = getappdata(groot, "TagGuiTests_confirms");
            if isempty(log)
                msg = "";
            else
                msg = log(end).Message;
            end
        end

        function f = findWindow(prefix)
            %FINDWINDOW The open figures whose name starts with PREFIX.
            f = findall(groot, "Type", "figure");
            f = f(startsWith(string({f.Name}), prefix));
        end

        function closeWindows(prefix)
            for f = reshape(TagGuiTests.findWindow(prefix), 1, [])
                uiresume(f);
            end
        end

        function v = variableValue(db, kind, id, name)
            %VARIABLEVALUE The current numeric value of variable NAME on a row (NaN if none).
            v = NaN;
            T = db.getVariables(kind, id);
            if height(T) == 0
                return
            end
            r = find(string(T.variable) == name, 1);
            if ~isempty(r)
                v = double(T.value_num(r));
            end
        end

        function ed = editorParts(f)
            %EDITORPARTS The tag editor's controls, found by type and text.
            ed.Fig = f;
            dds = findall(f, "Type", "uidropdown");
            editable = arrayfun(@(d) logical(d.Editable), dds);
            ed.Ns = dds(~editable);
            ed.Value = dds(editable);
            btn = @(txt) findall(f, "Type", "uibutton", "Text", txt);
            ed.Add = btn("Add");
            ed.Set = btn("Set");
            ed.Remove = btn("Remove");
            ed.Close = btn("Close");
            ed.Table = findall(f, "Type", "uitable");
            labels = findall(f, "Type", "uilabel");
            grey = arrayfun(@(l) isequal(l.FontColor, [0.35 0.35 0.35]), labels);
            ed.Hint = labels(grey);
            ed.Status = findall(ed.Close.Parent, "-depth", 1, "Type", "uilabel");
        end

        function f = findEditor()
            f = findall(groot, "Type", "figure");
            f = f(startsWith(string({f.Name}), "Tags "));
        end

        function tf = resumed(f)
            %RESUMED Whether uiresume was called on F (uiwait waits on WaitStatus).
            tf = ~isvalid(f) || strcmp(get(f, "WaitStatus"), "inactive");
        end

        function closeEditors()
            for f = reshape(TagGuiTests.findEditor(), 1, [])
                uiresume(f);
            end
        end

        function stopTimers(ts)
            for t = ts
                if isvalid(t)
                    stop(t);
                    delete(t);
                end
            end
            TagGuiTests.closeEditors();
        end

        function shown = listed(ed)
            %LISTED The Tag column of the editor's list (display form).
            if isempty(ed.Table.Data)
                shown = strings(0, 1);
            else
                shown = reshape(string(ed.Table.Data.Tag), [], 1);
            end
        end

        function key(fig, k, mods, ch)
            %KEY Deliver a key press to FIG's KeyPressFcn as a uifigure would.
            if nargin < 4
                ch = '';
            end
            evt = struct("Key", char(k), "Modifier", {mods}, "Character", ch);
            feval(fig.KeyPressFcn, fig, evt);
        end

        function a = alerts()
            a = getappdata(groot, "TagGuiTests_alerts");
            if isempty(a)
                a = struct("Figure", {}, "Message", {}, "Title", {});
            end
        end

        function t = nonEmpty(s)
            s = string(s);
            t = s(strlength(s) > 0);
        end

        function restorePrefs(had, saved)
            if had
                setpref("CarasLabDBApp", "Prefs", saved);
            elseif ispref("CarasLabDBApp", "Prefs")
                rmpref("CarasLabDBApp", "Prefs");
            end
        end
    end
end
