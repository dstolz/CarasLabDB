classdef TagGuiTestsProgress < handle
    %TAGGUITESTSPROGRESS A progress dialog that tells a test each time the app asks about Stop.
    %
    %   Returned by the uiprogressdlg of this folder while a test has set the
    %   groot appdata "TagGuiTests_progressHook". It passes the properties the
    %   app uses on to the real dialog, and calls the hook, as hook(dialog),
    %   before it answers CancelRequested.
    %
    %   See also UIPROGRESSDLG (in this folder), TAGGUITESTS.

    properties (SetAccess = private)
        Real        % the real progress dialog
        Hook        % function handle, called as Hook(Real)
    end

    properties (Dependent)
        Title
        Message
        Value
        Indeterminate
        ShowPercentage
        CancelRequested
    end

    methods
        function obj = TagGuiTestsProgress(real, hook)
            obj.Real = real;
            obj.Hook = hook;
        end

        function v = get.CancelRequested(obj)
            obj.Hook(obj.Real);
            v = obj.Real.CancelRequested;
        end

        function v = get.Title(obj)
            v = obj.Real.Title;
        end

        function set.Title(obj, v)
            obj.Real.Title = v;
        end

        function v = get.Message(obj)
            v = obj.Real.Message;
        end

        function set.Message(obj, v)
            obj.Real.Message = v;
        end

        function v = get.Value(obj)
            v = obj.Real.Value;
        end

        function set.Value(obj, v)
            obj.Real.Value = v;
        end

        function v = get.Indeterminate(obj)
            v = obj.Real.Indeterminate;
        end

        function set.Indeterminate(obj, v)
            obj.Real.Indeterminate = v;
        end

        function v = get.ShowPercentage(obj)
            v = obj.Real.ShowPercentage;
        end

        function set.ShowPercentage(obj, v)
            obj.Real.ShowPercentage = v;
        end

        function close(obj)
            if isvalid(obj.Real)
                close(obj.Real);
            end
        end

        function delete(obj)
            if ~isempty(obj.Real) && isvalid(obj.Real)
                close(obj.Real);
            end
        end
    end
end
