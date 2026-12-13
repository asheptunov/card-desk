"""Request ordinary OS safe removal for the disk containing a selected folder."""
import ctypes
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import time


class EjectError(Exception):
    pass


BUSY = "Close files or apps using this drive, then try again."


def windows_shell(script, letter):
    if not re.fullmatch("[A-Za-z]", letter):
        raise EjectError("Choose a drive letter.")
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    return subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-STA", "-Command",
                           script.replace("LETTER", letter)], capture_output=True,
                          creationflags=subprocess.CREATE_NO_WINDOW, timeout=30)


def windows_target(path):
    volume = ctypes.create_unicode_buffer(1024)
    if not ctypes.windll.kernel32.GetVolumePathNameW(str(path), volume, len(volume)):
        raise EjectError("Reconnect the drive and choose its folder again.")
    if not re.fullmatch(r"[A-Za-z]:\\", volume.value):
        raise EjectError("Choose a folder on a USB drive with its own drive letter.")
    letter = volume.value[0]
    if volume.value.casefold() == Path(os.environ["SystemRoot"]).anchor.casefold():
        raise EjectError("Windows uses this drive.")
    # Only the validated drive letter enters the command. Never walk up to a hub.
    script = r"""
$ErrorActionPreference = 'Stop'
$disk = Get-Partition -DriveLetter 'LETTER' | Get-Disk
if ($disk.BusType -ne 'USB' -or $disk.IsBoot -or $disk.IsSystem) { exit 2 }
$id = (Get-CimInstance Win32_DiskDrive -Filter "Index=$($disk.Number)").PNPDeviceID
while ($id -and $id -notlike 'USB\VID_*') {
    $parent = (Get-PnpDeviceProperty -InstanceId $id -KeyName DEVPKEY_Device_Parent).Data
    $children = (Get-PnpDeviceProperty -InstanceId $parent -KeyName DEVPKEY_Device_Children).Data
    if (@($children).Count -gt 1 -and $children -contains $id) {
        # Shared reader. Never eject the parent or its other slots.
        if ($disk.NumberOfPartitions -eq 1 -and
            [IO.DriveInfo]::new('LETTER:\').DriveType -eq 'Removable') { exit 4 }
        exit 3
    }
    if (@($children).Count -ne 1 -or $children[0] -ne $id) { exit 3 }
    $id = $parent
}
if (!$id) { exit 3 }
$id
"""
    result = windows_shell(script, letter)
    if result.returncode == 4:
        return Path(volume.value)
    if result.returncode == 2:
        raise EjectError("Choose a folder on an external USB drive.")
    if result.returncode:
        raise EjectError("Use Safely Remove Hardware in Windows for this device.")
    instance = result.stdout.decode("ascii").strip()
    if not instance.upper().startswith("USB\\VID_"):
        raise EjectError("Use Safely Remove Hardware in Windows for this device.")
    return instance


def windows_eject_media(root):
    # Explorer dispatches the verb asynchronously. Keep its COM host alive
    # while the reader processes the request, then verify removal separately.
    result = windows_shell(r"""
$ErrorActionPreference = 'Stop'
$disk = Get-Partition -DriveLetter 'LETTER' | Get-Disk
if ($disk.BusType -ne 'USB' -or $disk.IsBoot -or $disk.IsSystem -or
    $disk.NumberOfPartitions -ne 1 -or [IO.DriveInfo]::new('LETTER:\').DriveType -ne 'Removable') { exit 2 }
Add-Type -AssemblyName System.Windows.Forms
$shell = New-Object -ComObject Shell.Application
$drive = $shell.Namespace(17).ParseName('LETTER:\')
$drive.InvokeVerb('eject')
for ($i=0; $i -lt 100; $i++) {
    [System.Windows.Forms.Application]::DoEvents()
    Start-Sleep -Milliseconds 100
    if ($i % 5 -eq 4 -and ![IO.DriveInfo]::new('LETTER:\').IsReady) { break }
}
""", root.drive[0])
    if result.returncode:
        raise EjectError("Use Eject in File Explorer for this card.")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    for _ in range(8):
        if not kernel.GetVolumeInformationW(str(root), None, 0, None, None, None, None, 0):
            if ctypes.get_last_error() in (3, 15, 21):  # path gone, drive gone, no media
                return
        time.sleep(.25)
    raise EjectError(f"Windows hasn’t confirmed removal. In File Explorer, right-click {root.drive} and choose Eject.")


def windows_eject(path):
    instance = windows_target(path)
    if isinstance(instance, Path):
        windows_eject_media(instance)
        return f"Safe to remove the card from {instance.drive}"
    cfg = ctypes.windll.cfgmgr32
    node = ctypes.c_ulong()
    if cfg.CM_Locate_DevNodeW(ctypes.byref(node), instance, 0):
        raise EjectError("Reconnect the drive and choose its folder again.")
    for attempt in range(2):
        veto = ctypes.c_int()
        holder = ctypes.create_unicode_buffer(512)
        result = cfg.CM_Request_Device_EjectW(node, ctypes.byref(veto), holder, len(holder), 0)
        if result == 0:
            return
        # CR_REMOVE_VETOED with an outstanding open, application, or service.
        if result != 0x17 or veto.value not in (3, 4, 5, 6):
            raise EjectError("Windows declined the eject request. Check Safely Remove Hardware for details.")
        if attempt == 0:
            time.sleep(1)
    raise EjectError(BUSY)


def mac_target(path):
    mount = path
    while not mount.is_mount():
        mount = mount.parent
    info = subprocess.run(["/usr/sbin/diskutil", "info", "-plist", str(mount)],
                          capture_output=True, timeout=15)
    if info.returncode:
        raise EjectError("Reconnect the drive and choose its folder again.")
    disk = plistlib.loads(info.stdout)
    if mount == Path("/") or disk.get("Internal") is not False or disk.get("MountPoint") != str(mount):
        raise EjectError("Choose a folder on an external drive.")
    return mount


def eject_available(folder):
    if not folder:
        return False
    try:
        path = Path(folder).resolve(strict=True)
        if sys.platform == "win32":
            windows_target(path)
        elif sys.platform == "darwin":
            mac_target(path)
        else:
            return False
        return True
    except (EjectError, OSError, ValueError, subprocess.SubprocessError, plistlib.InvalidFileException):
        return False


def mac_eject(path):
    mount = mac_target(path)
    result = subprocess.run(["/usr/sbin/diskutil", "eject", str(mount)], capture_output=True)
    if result.returncode:
        raise EjectError(f"macOS could not eject the drive. {BUSY}")


def eject_drive(folder):
    path = Path(folder).resolve(strict=True)
    if sys.platform == "win32":
        return windows_eject(path)
    elif sys.platform == "darwin":
        mac_eject(path)
    else:
        raise EjectError("Use your file manager to eject this drive.")
