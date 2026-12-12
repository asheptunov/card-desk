"""Local file browser for reviewing shoots before import."""
import io
import os
from pathlib import Path


IMAGE_TYPES = {".jpg",".jpeg",".png",".webp",".bmp",".gif",".tif",".tiff"}
RAW_TYPES = {".arw",".dng",".nef",".cr2",".cr3",".raf",".rw2",".orf",".pef"}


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
