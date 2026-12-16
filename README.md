# Card Desk

Card Desk copies camera originals into shoot folders on an external drive. It reads capture times across DCIM folders and Sony video folders, checks previously staged and archived files by SHA-256, and verifies each copy before publishing it.

## Install

Download the [latest release](https://github.com/asheptunov/card-desk/releases/latest). Choose the Windows x64 installer or the macOS package for Apple Silicon (arm64) or Intel (x64). The installer recipe bundles Python and the WebGL view. On Windows it downloads the Microsoft Edge WebView2 Runtime from Microsoft if needed. Windows installs to your user account and adds a Start menu shortcut. macOS installs Card Desk in your home Applications folder. The first-release installers are unsigned by a commercial publisher and the macOS packages are unnotarized.

## Import

1. Open **Import…** and choose **Source** (the card or folder to read) and **Destination** (the library folder to import into). Card Desk remembers both on this computer. If a location is unavailable, reconnect it or choose a replacement.
2. Choose **Scan folders**. A successful scan opens the review automatically. Name each date group, reuse a staged folder, or split a day into shoots.
3. Reopen **Import…** and choose **Import files**. New files go into date-named folders under the primary destination. Preview subsequent cards against the same library.

Use **Cancel scan** or **Cancel import** to stop the current operation. Scan the folders again after cancelling an import.

Each folder row has an **Eject** button for the drive containing that folder. Card Desk enables it for supported external drives while idle. Eject stays disabled for internal disks, including the Windows system drive.
On Windows, a single-partition removable card in a shared USB reader can be ejected separately. Wait for Card Desk to confirm removal before taking the card out.

Copy mode keeps the originals on the card. Its SQLite history on the library drive remembers confirmed imports, including files later culled. A history match means a file was imported previously. It does not verify the current health or existence of a backup. An interrupted import can be resumed by previewing again. A sudden shutdown may leave a hidden partial file in the staging folder.

### Organize photos on the same drive

To reorganize a library in place, select **Move** and choose the same library or drive for **Source** and **Destination**. You can also choose an **Output** folder inside the source. Scan with **Include subfolders** enabled. The folder map and timeline start with one group per folder containing supported files and zero moves planned. Split, merge or rename shoots, then choose **Move N files** to apply the edits. A merge keeps the selected target folder. New shoot names are relative to Output. Additional destination search folders provide duplicate matches in the file details. Empty source folders and unsupported files stay where they are.

In **Import…**, select **Move** in the **Copy / Move** control. For example, select `E:\Pictures\Unsorted` as **Source** and `E:\Pictures` as **Destination**. Choose **Scan folders**, review the date groups and any shoot edits, then reopen **Import…** and choose **Move N files**. A shoot named `Beach` lands in `E:\Pictures\Beach`. Card Desk opens in Copy mode each time.

Move searches the selected source folders for your configured media and companion types. It checks files currently present elsewhere in the destination tree for duplicates. Files marked **Already found** and unsupported files stay in the source. If a companion set is partly new, the set moves together. A filename conflict places the incoming files in a numbered subfolder of the shoot. Move renames files on the same volume, checks source metadata against the scan, and checks size and modification time after each rename. Move skips content verification and leaves verified copy history unchanged. Scans can still read files to compare potential duplicates. After cancelling, scan again to review the remaining files.

### Search folders and output patterns

Use **+** in **Source** or **Destination** to add a folder. Each row has its own **Include subfolders** checkbox. Destination search folders are checked for existing files.

**Output** shows the full output path. **Choose…** opens the native folder picker and saves the selected starting folder immediately. Click the underlined part of the path to edit the pattern. In the pattern editor, **Use first destination folder** restores the default starting folder when you choose **Apply**. Type folder names, use / for nested folders and insert capture-date tokens with the Date, Year, Month and Day buttons. The default `{date}` produces a folder such as `2026-10-04`. For example, `Photos to cull/{year}/{date}` produces `Photos to cull/2026/2026-10-04`. Review the resulting folders before starting the transfer. When capture metadata is unavailable, Card Desk uses file modification time.

The settings cog contains recognized media and companion extensions, the free-space reserve and partial import options.

### Scan and import progress

The Import dialog and workspace show Card Desk’s file reads and writes averaged over the last two seconds. Reads include cached data, checksum checks and verification passes. Folder searches can show zero while listing filenames, and same-drive moves rename files without rewriting their contents. The rates exclude database writes and other apps.

Reading dates, scanning and moving use file counts. Copying and verifying uses bytes for the progress bar and percentage, with the current file number alongside. A large file can take longer than several small ones. Verification must finish before the copy reaches 100%.

Card Desk searches the source and destination at the same time. Each search estimates time left from the space used on that drive and the recent rate of finding file bytes. The source counts files in the selected source folders. The destination counts media and companion bytes in the selected comparison folders. One countdown below the progress bar shows the longer remaining search time. When one search finishes, it follows the remaining drive. Unrelated files on a drive can make its estimate too long, especially when you select a folder on a larger disk. If drive usage is unavailable, the file count still updates.

## Review shoots

Hover over a capture to see its exact date and time on the ruler. While choosing a split, the **Before** and **After** labels show the last capture of the first part and the first capture of the second. Each guide points to that capture’s time on the timeline.

Choose **Expand** next to **Folder connections** or **Capture timeline** to fill the Card Desk window with that pane. **Restore** or **Esc** brings back the split view. With focus inside either pane, **Shift + Enter** toggles its expanded view.

Use **Row height** to fit more shoots vertically. With focus in the timeline, **Alt + [** reduces row height and **Alt + ]** increases it. At **40%** and **60%** row height, shoot names sit inside the timeline blocks. Set row height to **80%** or higher to see thumbnail previews again.

In the folder map, right-click a source or destination folder and choose **Show in timeline**, or focus the folder and press **Alt + T**. The timeline frames the folder’s capture range and focuses the shoot containing its first capture.

After a preview, the **Timeline** shows capture density and the proposed shoot windows. Pick a date, select a capture and zoom in to inspect a crowded stretch. Use Alt + ← / → to browse files. The timeline shows representative photos automatically. Zoom in to reveal more photos, then inspect individual captures before splitting. Darker intervals contain more captures. The **Show** menu includes source folder and file type, plus camera, lens and approximate coordinates when available in the photo header. Locations are rounded to two decimal places and processed locally.

Source and destination folders appear together above the timeline. Each outline encloses one folder. The flat ends of the bands show file counts. Hover anywhere along a band or over a section without a connection to see its count and status. Colored bands follow files to copy, and gray bands connect files already found in a shoot folder. Gray sections that end at a folder represent other existing files or source matches with no known shoot. Sand-colored sections show unsupported files. Hover over a folder heading to trace its bands, or over a band to see its endpoints. Click a heading or band to keep it selected and inspect its files. Click the map background or press Esc while the map has focus to clear the selection. With animations enabled, small particles travel from source to destination along the colored copy bands. Particles drift slowly until you hover over or select a band, folder or linked shoot. The highlighted streams accelerate and fill in with twice as many particles. Other streams dim and keep drifting. Small bands have a minimum thickness so they remain easy to select. With a folder heading focused, use the up and down arrows to preview its bands and Enter to select. **Zoom to selection** fits those captures. **Clear selection** shows the full plan again.

Select a shoot on the timeline and open **Shoot actions**, or right-click the shoot. **Merge shoots** (Alt + M) lets you point to another shoot and click to keep its destination folder. To merge several, Shift-click a range or Ctrl-click individual shoots (⌘-click on macOS) in the timeline or destination folder map. Choose **Merge shoots**, then click the selected shoot whose name you want to keep. The shoot outlines pull toward the pointer. The source emits particles and nearby destinations draw them inward. Hover over a destination to direct new particles toward it. Each particle already in flight finishes its own path. Intervening shoots move aside during the preview.

**Split shoot** (Alt + S) zooms into a small shoot from the overview. A close view keeps its zoom and pans only if the shoot is offscreen. Move across the filmstrip to preview the two captures on either side of the cut, including captures between the displayed thumbnails. Triangles mark the two resulting edges. WebGL enlarges the photos on both sides of the cut. Click to split. The new folder gets the next available numbered suffix, such as `Morning-2`. Press **F2** (**Return** on macOS) to rename it. While editing, use ← / → to preview, Enter to apply, or press Esc, right-click, or click away to cancel. These edits affect the incoming files in the current scan. Previously imported files stay in their library folders.

Use **↶** and **↷** to undo and redo splits, merges and folder assignments in the current viewer. With the review focused, use Ctrl + Z to undo and Ctrl + Shift + Z or Ctrl + Y to redo (⌘ + Z and ⌘ + Shift + Z on macOS). Plan edits keep your timeline zoom and position. A new scan starts a new history.

Double-click a shoot, or focus it and press F, to open its filmstrip. Use the wheel or arrow keys to move one capture at a time. Drag across the miniature filmstrip to jump through the shoot. Press S to compare the two files on either side of a cut, then Enter to split or Esc to return to browsing.

Click a shoot on the timeline or select its destination heading and press **F2** (**Return** on macOS) to open **Rename shoot**. Type the new name and press Enter, or Esc to cancel. **Change folder** lets you choose another destination, including an existing shoot or a folder for just the files on one ribbon. **Browse source files** shows the files on the card in the current selection. When the destination folder already exists, **Browse destination folder** shows the files on the library drive, including earlier imports.

In the folder map, right-click a heading, a ribbon, or a section inside a folder to act on those files. Choose **Zoom to selection** or use Ctrl + 9 (⌘ + 9 on macOS) to fit that part of the map vertically. Right-click the background in either pane for its zoom controls. Use Shift + F10 to open a menu from the keyboard. On a focused folder heading, use ↑ or ↓ to target a band first.

Supported photos and embedded camera previews open inside Card Desk. **Open file** uses the usual app for that file type.

## Scan statistics

Enable **Settings → Show scan statistics**, then start a scan. The overlay shows file data read from the source and destination, completed checksum cache hits, newly computed checksums and bytes hashed, reuse within the scan, and import history matches. Search, date reading, and comparison times can overlap. File data includes media headers, companion metadata, comparison samples and full checksum reads. On Windows, volume reads show storage activity from all apps on each supported drive during the scan. Two folders on the same volume share one counter. The overlay keeps the final figures after a completed scan.

## Comparison cache

Previews reuse completed SHA-256 checksums from a local cache on this computer, including checksums from an interrupted preview. Each scan inventories both drives again. A cache hit requires matching file identity, size, timestamps, and short samples from the beginning, middle, and end. An edit that preserves all of these can evade cache invalidation. Choose **Settings → Clear checksum cache**, then **Scan folders**, to force fresh hashes. Clearing the cache preserves your photos and the destination’s confirmed import history. New copies still receive full read-back verification.

## Updates

Installed copies check the latest stable release on startup if a day has passed since the last successful check, and periodically while open. **Updates → Check for Updates Now** checks immediately. A newer installer for your platform is downloaded in the background, checked against GitHub's published SHA-256 digest, and installed when you quit. Choose **Restart to apply update** to install immediately and reopen Card Desk automatically. The button becomes available once any active operation finishes. Disable automatic updates in the same menu. Update checks send your IP address and Card Desk version to GitHub. Downloads also identify the installer for your computer.

## Error reports

Failed previews, imports, and interface callbacks save a local report. Use **Settings → Error reports…** to find the ten most recent reports, or open the new report from the error dialog. Reports include the traceback, selected paths, and available file and progress context. They stay on your computer unless you choose to share one.

## Development and releases

Install Pillow and pywebview in Python 3.12 with `python -m pip install Pillow pywebview==6.2.1`. Run `python card_desk.py` or `python run_card_desk.py` to open Card Desk. On Windows, the app uses Microsoft Edge WebView2.

Run `python run_card_desk.py --check` to exercise the embedded charts, scan a temporary card, and check thumbnail loading and keyboard selection. Run `python -m unittest discover -s tests` for the offline tests.

For a standalone test build, install `PyInstaller==6.22.3` and `certifi` in the same interpreter, then run `python run_card_desk.py --build`. The launcher builds in a fresh directory under `dist/`, smoke-tests the executable and prints its path.

To measure chart performance with a scan open, enable **Import… → Settings ⚙ → Show hover timing** and choose **Measure hover**. The [standalone chart](prototypes/gpu_preview.html) also includes a sample dataset.

Set `VERSION` in `updates.py`, commit, tag the commit `vX.Y.Z`, and push the tag. The release workflow builds Windows x64, macOS arm64, and macOS x64, installs each package, smoke-tests the installed app, and publishes all three assets. Creating a new tag from the release page also triggers the tag push. To rebuild a previously tagged version with a newer packaging recipe, use Run workflow and enter its existing version tag. Leave the tag empty in Run workflow to build and test the installed app from the selected branch. This run only uploads test artifacts. Branch pushes and pull requests do not run release CI.
