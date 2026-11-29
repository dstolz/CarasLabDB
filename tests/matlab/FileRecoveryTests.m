classdef FileRecoveryTests < matlab.unittest.TestCase
%FILERECOVERYTESTS The judgments behind finding a missing file, without a database or a display.
%
%   CarasLabDBApp.fileAccess -- whether a recorded file can be reached on
%   this computer, and if not, why -- and CarasLabDBApp.recoveryVerdict --
%   what a search found, in plain language. Both are what the file-location
%   window and the find-missing-files dialog show; the dialogs themselves
%   are tested in TagGuiTests (find files, locate file).
%
%   The rule under test: a file is reported missing only when its storage
%   location is reachable and its folder can be listed; a match is only
%   ever a checksum match; an incomplete search is never "No match".
%
%   results = runtests("tests/matlab/FileRecoveryTests.m")
%
%   See also CARASLABDBAPP.FILEACCESS, CARASLABDBAPP.RECOVERYVERDICT, TAGGUITESTS.

    properties
        Mount string = ""       % a storage root made for the test
    end

    methods (TestMethodSetup)
        function makeMount(tc)
            tc.Mount = string(tempname);
            mkdir(tc.Mount);
            tc.addTeardown(@() rmdir(tc.Mount, "s"));
            FileRecoveryTests.write(tc.Mount, "keep.txt", uint8('k'));   % not empty: mounted
        end
    end

    methods (Test)
        % ---- fileAccess: what is not "missing" ------------------------------
        function aRootNotMappedIsNotMissing(tc)
            a = CarasLabDBApp.fileAccess("", "G-1/s1/raw.dat");
            tc.verifyEqual(a.State, "not_mapped");
            tc.verifyFalse(a.Missing);
            tc.verifyFalse(a.CanSearch);
        end

        function aShareThatIsNotThereIsNotMissing(tc)
            a = CarasLabDBApp.fileAccess(string(tempname), "G-1/s1/raw.dat", RootName="nas-main");
            tc.verifyEqual(a.State, "unavailable");
            tc.verifyEqual(a.Title, "The storage location cannot be reached from this computer.");
            tc.verifySubstring(a.Message, "has NOT been reported missing");
            tc.verifyFalse(a.Missing);
            tc.verifyFalse(a.CanSearch, "nothing to search while the NAS is not there");
        end

        function anEmptyShareIsNotMissing(tc)
            empty = string(tempname);
            mkdir(empty);
            tc.addTeardown(@() rmdir(empty, "s"));
            a = CarasLabDBApp.fileAccess(empty, "G-1/s1/raw.dat");
            tc.verifyEqual(a.State, "root_empty", "an unmounted share looks like an empty folder");
            tc.verifyFalse(a.Missing);
            tc.verifyFalse(a.CanSearch);
        end

        function aFolderOfAnotherRootIsRefused(tc)
            FileRecoveryTests.write(tc.Mount, ".caraslabdb-root.json", ...
                uint8('{"name": "nas-other", "root_id": 9}'));
            a = CarasLabDBApp.fileAccess(tc.Mount, "G-1/raw.dat", RootName="nas-main");
            tc.verifyEqual(a.State, "wrong_root");
            tc.verifySubstring(a.Message, "is storage location nas-other, not nas-main");
            tc.verifyFalse(a.Missing);
            b = CarasLabDBApp.fileAccess(tc.Mount, "", RootName="nas-other");
            tc.verifyEqual(b.State, "root_ok", "its own marker is accepted");
        end

        function aFolderThatCannotBeListedIsNotMissing(tc)
            tc.assumeFalse(ispc, "chmod permissions are a Unix test");
            FileRecoveryTests.write(tc.Mount, "G-1/s1/raw.dat", uint8('r'));
            locked = fullfile(tc.Mount, "G-1", "s1");
            system("chmod 000 '" + locked + "'");
            tc.addTeardown(@() system("chmod 755 '" + locked + "'"));
            tc.assumeTrue(isempty(dir(locked)), "this account lists folders without permission (root?)");
            a = CarasLabDBApp.fileAccess(tc.Mount, "G-1/s1/raw.dat");
            tc.verifyEqual(a.State, "folder_unreadable");
            tc.verifySubstring(a.Message, "has NOT been reported missing");
            tc.verifyFalse(a.Missing);
            tc.verifyFalse(a.CanSearch);
        end

        function aFileThatCannotBeReadIsAccessDenied(tc)
            tc.assumeFalse(ispc, "chmod permissions are a Unix test");
            FileRecoveryTests.write(tc.Mount, "G-1/raw.dat", uint8('r'));
            file = fullfile(tc.Mount, "G-1", "raw.dat");
            system("chmod 000 '" + file + "'");
            tc.addTeardown(@() system("chmod 644 '" + file + "'"));
            fid = fopen(file, "r");
            if fid >= 0
                fclose(fid);
            end
            tc.assumeTrue(fid < 0, "this account reads files without permission (root?)");
            a = CarasLabDBApp.fileAccess(tc.Mount, "G-1/raw.dat");
            tc.verifyEqual(a.State, "access_denied");
            tc.verifyEqual(a.Title, "The file is there, but this computer may not read it.");
            tc.verifyFalse(a.Missing);
            tc.verifyFalse(a.CanSearch);
        end

        % ---- fileAccess: present, changed, missing --------------------------
        function aFileInItsPlaceIsPresent(tc)
            FileRecoveryTests.write(tc.Mount, "G-1/s1/raw.dat", uint8('abc'));
            a = CarasLabDBApp.fileAccess(tc.Mount, "G-1/s1/raw.dat", ExpectedBytes=3, ...
                RootName="nas-main");
            tc.verifyEqual(a.State, "present");
            tc.verifyEqual(a.LocalPath, string(fullfile(tc.Mount, "G-1", "s1", "raw.dat")));
            tc.verifyFalse(a.Missing);
            tc.verifyFalse(a.CanSearch);
            b = CarasLabDBApp.fileAccess(tc.Mount, "G-1\s1\raw.dat");
            tc.verifyEqual(b.State, "present", "a backslash is read as '/', as the database does");
        end

        function aFileOfAnotherSizeIsNotTheRecording(tc)
            FileRecoveryTests.write(tc.Mount, "G-1/raw.dat", uint8('abcd'));
            a = CarasLabDBApp.fileAccess(tc.Mount, "G-1/raw.dat", ExpectedBytes=3);
            tc.verifyEqual(a.State, "changed");
            tc.verifySubstring(a.Message, "changed or replaced");
            tc.verifyFalse(a.Missing, "something is there; it is not reported missing");
            tc.verifyTrue(a.CanSearch, "the original may be elsewhere");
        end

        function aMovedFileIsMissingAndTheSearchStartsInItsFolder(tc)
            FileRecoveryTests.write(tc.Mount, "G-1/s1/renamed.dat", uint8('abc'));
            a = CarasLabDBApp.fileAccess(tc.Mount, "G-1/s1/raw.dat", ExpectedBytes=3);
            tc.verifyEqual(a.State, "missing");
            tc.verifyEqual(a.Title, "Recording not found at its expected location.");
            tc.verifyTrue(a.Missing);
            tc.verifyTrue(a.CanSearch);
            tc.verifyEqual(a.Folder, string(fullfile(tc.Mount, "G-1", "s1")), ...
                "a renamed file is in the folder it was in");
        end

        function aMovedFolderStartsTheSearchHigher(tc)
            FileRecoveryTests.write(tc.Mount, "G-1/other/x.dat", uint8('x'));
            a = CarasLabDBApp.fileAccess(tc.Mount, "G-1/s1/deep/raw.dat");
            tc.verifyEqual(a.State, "missing");
            tc.verifyEqual(a.Folder, string(fullfile(tc.Mount, "G-1")), ...
                "the deepest folder of the path that is still there");
        end

        function aFolderAtThePathIsNotTheFile(tc)
            FileRecoveryTests.write(tc.Mount, "G-1/raw.dat/inside.txt", uint8('x'));
            a = CarasLabDBApp.fileAccess(tc.Mount, "G-1/raw.dat");
            tc.verifyEqual(a.State, "not_a_file");
            tc.verifyFalse(a.Missing);
        end

        function fileAccessOnlyReads(tc)
            FileRecoveryTests.write(tc.Mount, "G-1/raw.dat", uint8('abc'));
            file = fullfile(tc.Mount, "G-1", "raw.dat");
            before = dir(file);
            CarasLabDBApp.fileAccess(tc.Mount, "G-1/raw.dat", ExpectedBytes=3);
            CarasLabDBApp.fileAccess(tc.Mount, "G-1/gone.dat");
            after = dir(file);
            tc.verifyEqual([after.bytes, after.datenum], [before.bytes, before.datenum]);
            listing = dir(fullfile(tc.Mount, "**", "*"));
            names = string({listing(~[listing.isdir]).name});
            tc.verifyEqual(sort(names), sort(["keep.txt", "raw.dat"]), "nothing was added");
        end

        % ---- recoveryVerdict ------------------------------------------------
        function oneChecksumMatchIsVerified(tc)
            [kind, label, text] = CarasLabDBApp.recoveryVerdict(FileRecoveryTests.found(1, 0, 0, false));
            tc.verifyEqual([kind, label], ["verified", "Verified match"]);
            tc.verifySubstring(text, "checksum");
        end

        function identicalCopiesAreMultipleMatches(tc)
            [kind, label, text] = CarasLabDBApp.recoveryVerdict(FileRecoveryTests.found(2, 0, 1, false));
            tc.verifyEqual([kind, label], ["multiple", "Multiple matches"]);
            tc.verifySubstring(text, "Nothing is chosen for you");
        end

        function aNameOrSizeAloneIsNeverAMatch(tc)
            % Files with the name and the size, but other contents.
            [kind, label] = CarasLabDBApp.recoveryVerdict(FileRecoveryTests.found(0, 0, 3, false));
            tc.verifyEqual([kind, label], ["none", "No match"]);
            % Candidates of the right size that were not read to the end.
            [kind, label, text] = CarasLabDBApp.recoveryVerdict(FileRecoveryTests.found(0, 2, 0, false));
            tc.verifyEqual([kind, label], ["possible", "Possible match"]);
            tc.verifySubstring(text, "cannot be used until it is verified");
        end

        function anIncompleteSearchIsNeverNoMatch(tc)
            c = FileRecoveryTests.found(0, 0, 0, true);
            c.Why = "2 folder(s) could not be opened";
            [kind, label, text] = CarasLabDBApp.recoveryVerdict(c);
            tc.verifyEqual([kind, label], ["incomplete", "Search incomplete"]);
            tc.verifySubstring(text, "2 folder(s) could not be opened");
            c.Unverified = 1;
            tc.verifyEqual(CarasLabDBApp.recoveryVerdict(c), "possible", ...
                "an unread candidate is said as such, not as a finished search");
        end

        function aCompleteSearchWithNothingIsNoMatch(tc)
            [kind, label, text] = CarasLabDBApp.recoveryVerdict(FileRecoveryTests.found(0, 0, 0, false));
            tc.verifyEqual([kind, label], ["none", "No match"]);
            tc.verifySubstring(text, "Searched in nas-main:G-1 completely");
        end
    end

    methods (Static, Access = private)
        function c = found(verified, unverified, differs, incomplete)
            c = struct("Verified", verified, "Unverified", unverified, "Differs", differs, ...
                "Incomplete", incomplete, "Why", "", "Where", "nas-main:G-1");
        end

        function write(root, rel, bytes)
            %WRITE Write BYTES to the file REL ('/' separators) below folder ROOT.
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
    end
end
