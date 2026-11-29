function [kind, label, text] = recoveryVerdict(c)
%RECOVERYVERDICT What a search for one missing file found, in plain language.
%
%   [kind, label, text] = CarasLabDBApp.recoveryVerdict(c)
%
%   The one rule of the find-files dialog (SHOWFINDFILEDIALOG) for summing up
%   the search for one missing file. C is a struct with the fields
%       Verified     files whose checksum is the recorded one
%       Unverified   candidates that could have been the file (its size, or
%                    its name when no size is recorded) but were not read to
%                    the end: unreadable, or the search was stopped first
%       Differs      files with the file's name whose contents are known to
%                    be other (another size, or another checksum)
%       Incomplete   true when part of the search folder could not be looked
%                    at (a folder not listed, a search stopped, the storage
%                    location gone during the search)
%       Why          why it is incomplete, a phrase ("" when it is not)
%       Where        the folder searched, as shown to a person (e.g.
%                    "nas-main" or "nas-main:G-0421")
%
%   KIND, LABEL (the short word shown in the table) and TEXT (a sentence):
%       "verified"   "Verified match"    one file with the recorded checksum
%       "multiple"   "Multiple matches"  more than one: a person chooses
%       "possible"   "Possible match"    none verified, some not read: no
%                                         file is offered for recording
%       "incomplete" "Search incomplete" none found, and part of the folder
%                                         was not searched: not a "no match"
%       "none"       "No match"          the whole folder was searched
%   Only a checksum makes a match: a file's name or size alone never does.
%   A search that is incomplete is never reported as "No match".
%
%   See also CARASLABDBAPP/SHOWFINDFILEDIALOG.

    arguments
        c (1,1) struct
    end

    why = "";
    if isfield(c, "Why")
        why = string(c.Why);
    end
    where = "";
    if isfield(c, "Where")
        where = string(c.Where);
    end
    inWhere = "";
    if strlength(where) > 0
        inWhere = " in " + where;
    end

    if c.Verified > 1
        kind = "multiple";
        label = "Multiple matches";
        text = string(c.Verified) + " files with identical contents were found" + inWhere + ...
            ". Each is a verified copy; choose the one that is where the recording now " + ...
            "belongs. Nothing is chosen for you.";
    elseif c.Verified == 1
        kind = "verified";
        label = "Verified match";
        text = "Found" + inWhere + ": its contents are identical to the recording's " + ...
            "(SHA-256 checksum).";
    elseif c.Unverified > 0
        kind = "possible";
        label = "Possible match";
        text = string(c.Unverified) + " file(s)" + inWhere + " could be the recording, but " + ...
            "their contents were not checked to the end";
        if strlength(why) > 0
            text = text + " (" + why + ")";
        end
        text = text + ". A possible match cannot be used until it is verified.";
    elseif c.Incomplete
        kind = "incomplete";
        label = "Search incomplete";
        text = "Not found" + inWhere + ", but not all of it could be searched";
        if strlength(why) > 0
            text = text + "; " + why;
        end
        text = text + ". This is not a ""no match"": search again once that is fixed.";
    else
        kind = "none";
        label = "No match";
        text = "Searched" + inWhere + " completely: no file there has the recording's contents.";
        if c.Differs > 0
            text = text + " " + string(c.Differs) + " file(s) with its name have other " + ...
                "contents: they are not this recording.";
        end
        text = text + " Try a wider folder (Look in folder above) or another storage location.";
    end
end
