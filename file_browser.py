"""Local file browser for reviewing shoots before import."""
import io
import os
from pathlib import Path


IMAGE_TYPES = {".jpg",".jpeg",".png",".webp",".bmp",".gif",".tif",".tiff"}
RAW_TYPES = {".arw",".dng",".nef",".cr2",".cr3",".raf",".rw2",".orf",".pef"}


VIDEO_TYPES = {".mp4", ".m4v", ".mov", ".mts", ".m2ts", ".mxf", ".avi", ".wmv", ".mkv", ".webm"}
PREVIEW_TYPES = IMAGE_TYPES | RAW_TYPES | VIDEO_TYPES


def _video_thumbnail(path, bounds):
    if os.name != "nt":
        return None
    import ctypes as c
    from ctypes import wintypes as w
    import struct
    from uuid import UUID
    from PIL import Image

    # IShellItemImageFactory uses the same installed thumbnail providers as Explorer.
    ole, shell, gdi, user = c.windll.ole32, c.windll.shell32, c.windll.gdi32, c.windll.user32
    iid = UUID("bcc18b79-ba16-442f-80c4-8a59c30c463b").bytes_le
    factory, bitmap = c.c_void_p(), w.HBITMAP()
    initialized = ole.CoInitializeEx(None, 0)
    if initialized < 0 and initialized != -2147417850:  # RPC_E_CHANGED_MODE: COM is already initialized.
        return None
    try:
        if shell.SHCreateItemFromParsingName(str(path.resolve()), None, iid, c.byref(factory)) < 0:
            return None
        methods = c.cast(factory, c.POINTER(c.POINTER(c.c_void_p))).contents
        release = c.WINFUNCTYPE(w.ULONG, c.c_void_p)(methods[2])
        get_image = c.WINFUNCTYPE(w.LONG, c.c_void_p, w.SIZE, w.DWORD, c.POINTER(w.HBITMAP))(methods[3])
        try:
            if get_image(factory, w.SIZE(*bounds), 8, c.byref(bitmap)) < 0:  # SIIGBF_THUMBNAILONLY
                return None
            info = c.create_string_buffer(32)  # BITMAP on 64-bit Windows (24 bytes on 32-bit).
            if not gdi.GetObjectW(bitmap, c.sizeof(info), c.byref(info)):
                return None
            width, height = struct.unpack_from("<ii", bytes(info), 4)
            if not (0 < width <= 4096 and 0 < height <= 4096):
                return None
            header = c.create_string_buffer(struct.pack("<IiiHHIIiiII",40,width,-height,1,32,0,0,0,0,0,0))
            pixels = c.create_string_buffer(width*height*4)
            user.GetDC.restype = w.HDC
            dc = user.GetDC(None)
            if not dc:
                return None
            try:
                if gdi.GetDIBits(w.HDC(dc),bitmap,0,height,pixels,header,0) != height:
                    return None
                return Image.frombytes("RGB",(width,height),pixels.raw,"raw","BGRX")
            finally:
                user.ReleaseDC(None,w.HDC(dc))
        finally:
            if bitmap:
                gdi.DeleteObject(bitmap)
            release(factory)
    finally:
        if initialized >= 0:
            ole.CoUninitialize()


def thumbnail(path, *, preview_size=None):
    from PIL import Image, ImageOps
    bounds = preview_size or (620, 420)

    def render(image):
        image.draft("RGB", bounds)
        image.thumbnail(bounds)
        return ImageOps.exif_transpose(image).convert("RGB")
    ext=path.suffix.lower()
    if ext in IMAGE_TYPES:
        with Image.open(path) as img:
            return render(img)
    if ext in VIDEO_TYPES:
        return _video_thumbnail(path, bounds)
    if ext not in RAW_TYPES:
        return None

    def embedded_preview(data, first_fit=False):
        pos = 0
        best = None
        best_area = 0
        while (start := data.find(b"\xff\xd8\xff", pos)) >= 0:
            pos = start + 3
            try:
                with Image.open(io.BytesIO(data[start:])) as img:
                    if img.format != "JPEG":
                        continue
                    if first_fit:
                        if max(img.size) >= max(bounds) and min(img.size) >= min(bounds):
                            return render(img)
                    elif img.width * img.height > best_area:
                        area = img.width * img.height
                        best = render(img)
                        best_area = area
            except (ValueError, OSError, Image.DecompressionBombError):
                continue
        return best

    limit = 12 * 1024 * 1024
    with path.open("rb") as stream:
        data = b""
        if preview_size:
            # Many camera RAWs store a complete, screen-sized JPEG near the front.
            data = stream.read(512 * 1024)
            preview = embedded_preview(data, first_fit=True)
            if preview is not None:
                return preview
        data += stream.read(limit - len(data))
    return embedded_preview(data)


def directory_files(folder):
    rows=[]
    def failed(error): raise error
    for base,dirs,files in os.walk(folder,onerror=failed):
        dirs[:]=[d for d in dirs if not d.startswith(".") and not (Path(base)/d).is_symlink()]
        for name in files:
            path=Path(base)/name
            if not name.startswith(".") and not path.is_symlink():
                rows.append((path,str(path.relative_to(folder))))
    return sorted(rows,key=lambda row:str(row[0]).casefold())
