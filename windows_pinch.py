"""Handle Windows zoom gestures alongside Tk's translated touchpad wheel events."""
import ctypes as ct
from ctypes import wintypes as wt


class Gesture(ct.Structure):
    _fields_ = [("size",wt.UINT),("flags",wt.DWORD),("kind",wt.DWORD),("target",wt.HWND),
                ("x",ct.c_short),("y",ct.c_short),("instance",wt.DWORD),("sequence",wt.DWORD),
                ("distance",ct.c_ulonglong),("extra",wt.UINT)]


def bind_pinch(widget,zoom,axis="x"):
    hwnd = widget.winfo_id()
    user = ct.windll.user32
    common = ct.windll.comctl32
    proc_type = ct.WINFUNCTYPE(ct.c_ssize_t,wt.HWND,wt.UINT,wt.WPARAM,wt.LPARAM,
                               ct.c_size_t,ct.c_size_t)
    common.DefSubclassProc.argtypes = [wt.HWND,wt.UINT,wt.WPARAM,wt.LPARAM]
    common.DefSubclassProc.restype = ct.c_ssize_t
    common.SetWindowSubclass.argtypes = [wt.HWND,proc_type,ct.c_size_t,ct.c_size_t]
    common.RemoveWindowSubclass.argtypes = [wt.HWND,proc_type,ct.c_size_t]
    user.GetGestureInfo.argtypes = [wt.HANDLE,ct.POINTER(Gesture)]
    user.CloseGestureInfoHandle.argtypes = [wt.HANDLE]
    previous = 0

    @proc_type
    def dispatch(window,message,wparam,lparam,ident,data):
        nonlocal previous
        if message == 0x0119:  # WM_GESTURE
            info = Gesture(size=ct.sizeof(Gesture))
            if user.GetGestureInfo(lparam,ct.byref(info)) and info.kind == 3:
                user.CloseGestureInfoHandle(lparam)
                distance = info.distance & 0xffffffff
                if previous and distance and not info.flags & 1:
                    position = info.x-widget.winfo_rootx() if axis=="x" else info.y-widget.winfo_rooty()
                    widget.after_idle(zoom,previous/distance,position)
                previous = 0 if info.flags & 4 else distance
                return 0
        return common.DefSubclassProc(window,message,wparam,lparam)

    if common.SetWindowSubclass(hwnd,dispatch,1,0):
        widget.bind("<Destroy>",lambda _:common.RemoveWindowSubclass(hwnd,dispatch,1),add=True)
