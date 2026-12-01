function dlg = uiprogressdlg(fig, varargin)
%UIPROGRESSDLG Test double used by TAGGUITESTS: lets a test act while the app reports progress.
%
%   This folder is on the path only while TagGuiTests runs, so that it
%   shadows MATLAB's uiprogressdlg for the app's code. The real
%   uiprogressdlg, whose handle TagGuiTests stores in the groot appdata
%   "TagGuiTests_realUiprogressdlg" before this folder is added, is always
%   shown. When the groot appdata "TagGuiTests_progressHook" holds a
%   function handle, the dialog is returned inside a TagGuiTestsProgress,
%   which calls that function, as hook(dialog), each time the app asks
%   whether Stop was pressed: the one point at which a test can change a
%   file while the app is reading it. Otherwise the real dialog is returned,
%   as without this folder.
%
%   See also TAGGUITESTS, TAGGUITESTSPROGRESS, UICONFIRM (in this folder).

    real = getappdata(groot, "TagGuiTests_realUiprogressdlg");
    dlg = real(fig, varargin{:});
    hook = getappdata(groot, "TagGuiTests_progressHook");
    if isa(hook, "function_handle")
        dlg = TagGuiTestsProgress(dlg, hook);
    end
end
