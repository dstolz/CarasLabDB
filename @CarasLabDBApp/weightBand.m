function [band, pctText] = weightBand(weightText, baselineText)
%WEIGHTBAND How a weight stands against a baseline weight: the 85/80 rule.
%
%   [band, pctText] = CarasLabDBApp.weightBand(weightText, baselineText)
%   compares a weight with a baseline weight, both decimal text in the same
%   units (71.9, 70.0, 1.5e3), exactly: as decimals (java.math.BigDecimal),
%   never as doubles, so a weight of exactly 85% or 80% of the baseline is
%   on the side the rule says.
%
%   BAND is
%       "critical"  the weight is 80% of the baseline or lower (red),
%       "low"       it is below 85% (orange),
%       "ok"        it is 85% or more,
%       ""          they cannot be compared: either text is blank or not a
%                   number, or the baseline is not more than 0.
%   PCTTEXT is 100 * weight / baseline, rounded half away from zero to one
%   decimal, or to as many more as it takes to be on the same side of 80
%   and 85 as the exact value (84.96 is shown 84.96, never 85.0 beside
%   "below 85%"); "" when BAND is "".
%
%   This is the rule, the colours and the rounding of the forms page's
%   subject card (design_docs/forms.md §2.3); the daily husbandry table
%   (showHusbandryEntry) uses it. Keep the two in step.
%
%   See also CARASLABDBAPP/SHOWHUSBANDRYENTRY, CARASLABDBAPP/PARSENUMBER.

    arguments
        weightText (1,1) string
        baselineText (1,1) string
    end

    band = "";
    pctText = "";
    w = local_decimal(weightText);
    b = local_decimal(baselineText);
    if isempty(w) || isempty(b) || b.signum() <= 0
        return
    end
    exact = w.multiply(java.math.BigDecimal('100'));      % 100 * weight, compared with pct * baseline
    if exact.compareTo(b.multiply(java.math.BigDecimal('80'))) <= 0
        band = "critical";
    elseif exact.compareTo(b.multiply(java.math.BigDecimal('85'))) < 0
        band = "low";
    else
        band = "ok";
    end
    for places = 1:30
        p = exact.divide(b, int32(places), java.math.RoundingMode.HALF_UP);   % HALF_UP: half away from zero
        if local_band(p) == band || places == 30
            pctText = string(char(p.toPlainString()));
            return
        end
    end
end

function d = local_decimal(t)
    %LOCAL_DECIMAL Decimal text as a java.math.BigDecimal, or [] if it is not one.
    %   The notation CarasLabDBApp.parseNumber accepts, without the comma
    %   (71.9, -0.5, .25, 1.5e3); nothing else is read.
    d = [];
    if ismissing(t)
        return
    end
    t = strtrim(t);
    if isempty(regexp(char(t), '^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$', 'once'))
        return
    end
    d = java.math.BigDecimal(char(t));
end

function band = local_band(p)
    %LOCAL_BAND The band of a percentage P (a BigDecimal).
    if p.compareTo(java.math.BigDecimal('80')) <= 0
        band = "critical";
    elseif p.compareTo(java.math.BigDecimal('85')) < 0
        band = "low";
    else
        band = "ok";
    end
end
