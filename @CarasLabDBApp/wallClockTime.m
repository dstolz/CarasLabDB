function t = wallClockTime(day, hh, mm, opts)
%WALLCLOCKTIME A time of day typed for a picked day, as a clock there read it.
%
%   t = CarasLabDBApp.wallClockTime(day, hh, mm) is HH:MM o'clock on the
%   calendar day DAY in this computer's time zone, as a zoned datetime.
%   DAY is a date picker's value, zoned or not: only its calendar day, as
%   it reads, is used. HH is the hour (0 to 23) and MM the minute (0 to 59)
%   that were typed.
%
%   t = CarasLabDBApp.wallClockTime(day, hh, mm, TimeZone=zone) is that
%   clock time in ZONE instead of "local" (the tests use it to stand on a
%   day the clocks change wherever they run).
%
%   The time is put on the unzoned day and only then given the zone, so it
%   is the time the clock showed. Adding hours(HH) to a zoned midnight adds
%   elapsed time instead, which is an hour off on the days the clocks
%   change: 14:05 on 2026-11-01 in New York would be stored as 13:05.
%
%   The file-disposition dialog and Find files… take the time a file was
%   deleted or moved through it; the daily husbandry table builds its time
%   the same way.
%
%   See also CARASLABDBAPP/SHOWFILEDISPOSITIONDIALOG,
%   CARASLABDBAPP/SHOWFINDFILEDIALOG, CARASLABDBAPP/SHOWHUSBANDRYENTRY.

    arguments
        day (1,1) datetime
        hh (1,1) double {mustBeInteger, mustBeInRange(hh, 0, 23)}
        mm (1,1) double {mustBeInteger, mustBeInRange(mm, 0, 59)}
        opts.TimeZone (1,1) string = "local"
    end

    day.TimeZone = "";                          % keep the day as it reads
    t = dateshift(day, "start", "day") + duration(hh, mm, 0);
    t.TimeZone = opts.TimeZone;                 % that clock time, in that zone
end
