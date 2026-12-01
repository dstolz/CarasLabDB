classdef Api
    % labclient.Api  The version of this package's interface, for the toolboxes that record through it.
    %   The package and the toolboxes that use it are separate checkouts, so
    %   a computer can have a toolbox that calls what its copy of the package
    %   does not have yet. A toolbox asks once, where it decides whether the
    %   lab database can be used here:
    %
    %     [ok, why] = labclient.Api.atLeast(3)   % WHY says what to do when it is older
    %     v = labclient.Api.Version              % a whole number
    %
    %   A package from before this class has no version to ask for (it is
    %   version 1 or 2), so a toolbox looks for the class first:
    %
    %     ok = exist("labclient.Api", "class") == 8 && labclient.Api.atLeast(3);
    %
    %   Version goes up by one whenever something a toolbox can call, or the
    %   meaning of something it calls, changes. It does not go up for a
    %   change no toolbox can see. What each version added:
    %
    %     1  The package as first shared: Bundles, Outbox, Sync, DB, Settings,
    %        Secrets, Roots, Hasher, Lamp, Panel, SubjectCache, the backends;
    %        records of no dataset that name their subject, husbandry events,
    %        tool hooks (Sync.registerTool), replacement files (Bundles.files
    %        with an item's Replaces).
    %     2  A dataset record that names no tool belongs to no toolbox by
    %        default: Bundles.toolOf gives Bundles.Untagged, and such records
    %        are sent only through the tool registered with
    %        Sync.registerTool(..., TakesUntagged=true); Sync.untaggedTool.
    %     3  This class. A replacement file may name ANY earlier version of
    %        the file (Sync.replaceFile follows it to the one at the path, in
    %        whatever order the records arrive). Bundles.problems says what
    %        the database would refuse in a record, and Outbox.put keeps such
    %        a record held, with the reason, instead of sending it to fail;
    %        Bundles.isTimeText is the one test of a time in a record.
    %        FakeBackend holds a record to the database's rules: the Detail
    %        fields of every event type, when a disposition happened, and the
    %        policy for a replaced file.
    %     4  labclient.SubjectCache's baseline_weight_g is the baseline only
    %        when the variable is in g or has no units; in kg or any other
    %        units it is NaN (it was the number whatever the units).
    %     5  A copy (Sync.copyOf) is never filed under an event that is not
    %        in force (retracted, or corrected while its files stayed with
    %        it), nor under another subject's event when the record's
    %        dataset gives its subject: such a record is held. A copy's
    %        other outputs are registered as files of that event too, and
    %        its inputs become that event's (an edges record). A files
    %        record of an event corrected since goes to its version in
    %        force; of a retracted one it is held (it waited forever).
    %        hardware_config joins Bundles.JsonDetail: carried as
    %        hardware_config_json text, and Bundles.event encodes a JSON
    %        column given as a value (a struct) once, when the record is
    %        made. Bundles.problems judges an analysis status that is not
    %        text (a number) and a dataset's recording_start. A claim is
    %        owned only while its heartbeat names it (Outbox.owns); a stale
    %        claim goes back with its note's flags. FakeBackend: Retracted,
    %        Superseded, eventRows(ActiveOnly=false), and a reused output
    %        file restored and its "replaces" recorded, as the database does.
    %     6  A replacement (Sync.replaceFile) whose Replaces names a row a
    %        correction superseded since (a correction of the event re-points
    %        its files to new rows of the same file) replaces that row's
    %        version in force; a version in force that is retracted, or at
    %        another place, is noted and left. Whether a file is gone is the
    %        file's, whichever of its rows a disposition was recorded against.
    %        Backend.fileDisposition (lab.artifact_disposition_latest).
    %        FakeBackend: RetractedArtifacts, SupersededArtifacts,
    %        artifacts(ActiveOnly=false) as lab.artifact_version, and every
    %        disposition read by file, as the database reads it.
    %     7  A file or folder name is held to the database's rule: printable
    %        ASCII only, none of < > : " | ? * (labclient.Roots.pathProblem).
    %        An output whose path below its root breaks it holds its record:
    %        Bundles.problems says so when the record is made (Outbox.put
    %        keeps it held, NotSendable), the sender when it places an
    %        output under a root (Sync). FakeBackend refuses such a path.
    %     8  Tags and variables for a toolbox to show, filter and plot by:
    %        the backends' entityTags and entityVariables (the current tags
    %        and variable values of rows of one kind), which
    %        SubjectCache.refresh now reads for its subjects and
    %        SubjectCache.tags and .variables give back from the file;
    %        labclient.Tags (the tag syntax and the filter grammar, on tags
    %        held here).
    %     9  Roots.locate keeps the case of a path's parts that are not on
    %        disk (it gave them in lower case on Windows). A record whose
    %        transaction fails for now (a deadlock, a serialization failure,
    %        a statement cancelled) steps aside instead of holding up the
    %        records behind it; the database starting up is tried again, not
    %        failed. An edge refused for another reason than a file still to
    %        come fails its edges record. A record sent again whose files
    %        carry no ids is never a copy of its own event. FakeBackend:
    %        dispositions and fileDisposition give "no successor" as a
    %        missing string, as the database does; recordEvent refuses two
    %        outputs that are one file; a Fail entry may name an EventId.
    %
    %   The version is about what toolboxes call. The format of a record
    %   (labclient.Bundles.Format) and the schema of the database
    %   (CarasLabDB.SchemaVersionExpected) have their own.
    %
    %   See also labclient.Bundles, labclient.Sync, labclient.CarasBackend.

    properties (Constant)
        Version = 9   % see the list above when this changes, and add to it
    end

    methods (Static)
        function [ok, why] = atLeast(needed)
            %atLeast  Whether this package's interface is version NEEDED or later; WHY is "" or what to do.
            arguments
                needed (1,1) double {mustBeInteger, mustBePositive}
            end
            ok = labclient.Api.Version >= needed;
            why = "";
            if ~ok
                why = sprintf("The labclient package on the MATLAB path is version %d of its interface; " + ...
                    "version %d or later is needed. Update the CarasLabDB checkout (git pull).", ...
                    labclient.Api.Version, needed);
            end
        end
    end
end
