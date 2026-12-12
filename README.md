# Card Desk

Card Desk copies camera originals into shoot folders on an external drive. It reads capture times across DCIM folders and Sony video folders, checks previously staged and archived files by SHA-256, and verifies each copy before publishing it.

## Install

Download the [latest release](https://github.com/asheptunov/card-desk/releases/latest). Choose the Windows x64 installer or the macOS package for Apple Silicon (arm64) or Intel (x64). The installer recipe bundles Python, Tk and the WebGL view. On Windows it downloads the Microsoft Edge WebView2 Runtime from Microsoft if needed. Windows installs to your user account and adds a Start menu shortcut. macOS installs Card Desk in your home Applications folder. The first-release installers are unsigned by a commercial publisher and the macOS packages are unnotarized.

## Import

1. Choose **Source** (the card or folder to read) and **Destination** (the library folder to import into). Card Desk remembers both on this computer. If a location is unavailable, reconnect it or choose a replacement.
2. Choose **Preview source**. Name each date group, reuse a staged folder, or split a day into shoots.
3. Choose **Import to destination**. New files go under `Photos to cull`. Preview subsequent cards against the same library.

Choose **Cancel preview** or **Cancel import** in the progress window, or press Esc. If you choose **Run in background**, the cancel button appears in the main window. After cancelling an import, choose **Preview source** again to see which files still need copying.

Card Desk keeps the originals on the card. Its SQLite history on the library drive remembers confirmed imports, including files later culled. A history match means a file was imported previously. It does not verify the current health or existence of a backup. An interrupted import can be resumed by previewing again. A sudden shutdown may leave a hidden partial file in the staging folder.

In **Settings**, choose which source subfolders to scan (or enter `.` for the whole source), the staging and optional archive folders relative to the destination, recognized media and sidecar extensions, and the free-space reserve. Browse to add source or archive folders one at a time, or choose a single import folder. You can also type relative paths directly, with one source or archive folder per line. The defaults use common camera folders, `Photos to cull` for staging, `Photos` for the archive, and a 1 GiB reserve. An empty destination works too. Enable partial import to take captures that fit and defer the rest. Recognized companion files are planned together. Filename collisions preserve different contents, and date grouping uses file modification time when capture metadata is unavailable.

### Search progress during preview

Card Desk searches the source and destination at the same time. Each search estimates time left from the space used on that drive and the recent rate of finding file bytes. The source counts files in the configured camera folders. The destination counts media and sidecar bytes across the archive and staging folders. One countdown below the progress bar shows the longer remaining search time. When one search finishes, it follows the remaining drive. Unrelated files on a drive can make its estimate too long, especially when you select a folder on a larger disk. If drive usage is unavailable, the file count still updates.

## Review shoots

After a preview, the **Timeline** shows capture density and the proposed shoot windows. Pick a date, select a capture and zoom in to inspect a crowded stretch. Use Alt + ← / → to browse files. WebGL shows representative photos on the timeline automatically. In Classic, turn on **Show photo thumbnails on shoots** in settings. Zoom in to reveal more photos, then inspect individual captures before splitting. Darker intervals contain more captures. The **Show** menu includes source folder and file type, plus camera, lens and approximate coordinates when available in the photo header. Locations are rounded to two decimal places and processed locally.

Source and destination folders appear together above the timeline. Each outline encloses one folder. The flat ends of the bands show file counts. Hover anywhere along a band or over a section without a connection to see its count and status. Colored bands follow files to copy, and gray bands connect files already found in a shoot folder. Gray sections that end at a folder represent other existing files or source matches with no known shoot. Sand-colored sections show unsupported files. Hover over a folder heading to trace its bands, or over a band to see its endpoints. Click a heading or band to keep it selected and inspect its files. Click the map background or press Esc while the map has focus to clear the selection. With animations enabled, small particles travel from source to destination along the colored copy bands. Particles drift slowly until you hover over or select a band, folder or linked shoot. The highlighted streams accelerate and fill in with twice as many particles. Other streams dim and keep drifting. Small bands have a minimum thickness so they remain easy to select. With a folder heading focused, use the up and down arrows to preview its bands and Enter to select. **Zoom to selection** fits those captures. **Clear selection** shows the full plan again.

Select a shoot on the timeline and open **Shoot actions**, or right-click the shoot. **Merge shoots** (Alt + M) lets you point to another shoot and click to keep its destination folder. To merge several, Shift-click a range or Ctrl-click individual shoots (⌘-click on macOS) in the timeline or destination folder map. Choose **Merge shoots**, then click the selected shoot whose name you want to keep. In WebGL the shoot outlines pull toward the pointer. The source emits particles and nearby destinations draw them inward. Hover over a destination to direct new particles toward it. Each particle already in flight finishes its own path. Classic points arrows at the destination. Intervening shoots move aside during the preview.

**Split shoot** (Alt + S) zooms into a small shoot from the overview. A close view keeps its zoom and pans only if the shoot is offscreen. Move across the filmstrip to preview the two captures on either side of the cut, including captures between the displayed thumbnails. Triangles mark the two resulting edges. WebGL enlarges the photos on both sides of the cut. Click to split. The new folder gets the next available numbered suffix, such as `Morning-2`. Press **F2** (**Return** on macOS) to rename it. While editing, use ← / → to preview, Enter to apply, or press Esc, right-click, or click away to cancel. These edits affect the incoming files in the current scan. Previously imported files stay in their library folders.

Use **↶** and **↷** to undo and redo splits, merges and folder assignments in the current viewer. With the review focused, use Ctrl + Z to undo and Ctrl + Shift + Z or Ctrl + Y to redo (⌘ + Z and ⌘ + Shift + Z on macOS). Plan edits keep your timeline zoom and position. A new scan starts a new history.

Click a shoot on the timeline or select its destination heading and press **F2** (**Return** on macOS) to open **Rename shoot**. Type the new name and press Enter, or Esc to cancel. **Change folder** lets you choose another destination, including an existing shoot or a folder for just the files on one ribbon. **Browse source files** shows the files on the card in the current selection. When the destination folder already exists, **Browse destination folder** shows the files on the library drive, including earlier imports.

In the folder map, right-click a heading, a ribbon, or a section inside a folder to act on those files. Choose **Zoom to selection** or use Ctrl + 9 (⌘ + 9 on macOS) to fit that part of the map vertically. Right-click the background in either pane for its zoom controls. Use Shift + F10 to open a menu from the keyboard. On a focused folder heading, use ↑ or ↓ to target a band first.

Supported photos and embedded camera previews open inside Card Desk. **Open file** uses the usual app for that file type.

## Scan statistics

Enable **Settings → Show scan statistics**, then start a scan. Both views show file data read from the source and destination, completed checksum cache hits, newly computed checksums and bytes hashed, reuse within the scan, and import history matches. Search, date reading, and comparison times can overlap. File data includes media headers, companion metadata, comparison samples and full checksum reads. On Windows, volume reads show storage activity from all apps on each supported drive during the scan. Two folders on the same volume share one counter. The overlay keeps the final figures after a completed scan.

## Comparison cache

Previews reuse completed SHA-256 checksums from a local cache on this computer, including checksums from an interrupted preview. Each scan inventories both drives again. A cache hit requires matching file identity, size, timestamps, and short samples from the beginning, middle, and end. An edit that preserves all of these can evade cache invalidation. Choose **Settings → Clear cache**, then **Preview source**, to force fresh hashes. Clearing the cache preserves your photos and the destination’s confirmed import history. New copies still receive full read-back verification.

## Updates

Installed copies check the latest stable release on startup if a day has passed since the last successful check, and periodically while open. **Updates → Check for Updates Now** checks immediately. A newer installer for your platform is downloaded in the background, checked against GitHub's published SHA-256 digest, and installed when you quit. Choose **Restart to apply update** to install immediately and reopen Card Desk automatically. The button becomes available once any active operation finishes. Disable automatic updates in the same menu. Update checks send your IP address and Card Desk version to GitHub. Downloads also identify the installer for your computer.

## Error reports

Failed previews, imports, and interface callbacks save a local report. Use **Settings → Error reports…** to find the ten most recent reports, or open the new report from the error dialog. Reports include the traceback, selected paths, and available file and progress context. They stay on your computer unless you choose to share one.

## Development and releases

From the checkout you want to test, run `python run_card_desk.py` with Python 3.12, Tk and Pillow. The launcher checks startup and renders a sample JPEG before opening the app. Run `python run_card_desk.py --check` for the timeline and folder map interaction checks, and `python -m unittest discover -s tests` for the offline unit tests.

For a standalone prototype, install the packaging dependencies in the same interpreter with `python -m pip install PyInstaller==6.22.3 certifi Pillow`, then run `python run_card_desk.py --build`. The launcher builds in a fresh directory under `dist/`, smoke-tests the executable and prints its path.

To test hover performance with 6,000 sample captures and 144 ribbons, run `python -m prototypes.hover_benchmark`. Add `--interactive` to explore the same sample in Card Desk. Open [the WebGL prototype](prototypes/gpu_preview.html) locally in a browser to compare the linked charts. In the WebGL desktop app, enable **Import… → Folder layout and settings… → Show hover timing**. When a chart is open, its **Hover timing** overlay offers **Measure hover** and displays the results. The benchmark times input handling, GPU drawing, animation frame intervals, and a separate GPU pixel readback pass.

To compare a real card, run `python -m prototypes.gpu_preview`, preview the source, then choose **Open GPU preview**. This opens a read-only snapshot of the chart in your browser. Folder names, counts and capture times go into a local temporary file that Card Desk removes when the prototype launcher closes.

The **standalone Windows trial** embeds these charts in WebView2. Install `pywebview==6.2.1` and Pillow, then run `python -m prototypes.web_desktop`. Open **Import…** (Alt + I), choose **Source** and **Destination**, then choose **Scan folders**. Choose **Review files** to return to the charts. Connected folders and scan settings from Card Desk are used as defaults. Hover over a timeline shoot to magnify a capture. Double-click a shoot, or focus it and press F, to expand it into a filmstrip. Each wheel tick or arrow key moves one capture. Drag across the miniature filmstrip to jump through the shoot. Press S or choose **Split shoot…** to compare the two incoming files on either side of a cut. Press Enter to split or Esc to return to browsing. Expand **Source files** to browse the files in a selected folder, ribbon, or shoot. The import dialog shows scan progress. Choose **Cancel scan** or press Esc in the dialog to discard the partial scan.

Right-click a shoot, folder, ribbon or section to browse files or edit the WebGL preview. Use **Shoot actions** for the same timeline commands. Each window owns its plan. After reviewing the assignments and available space, reopen **Import…** and choose **Import files** to copy and verify them. The dialog closes after a successful import. Use **Folder layout and settings…** in the dialog to configure the reserve or import what fits. Choose **Open classic view** in those settings to switch windows. Choose **Open WebGL view** to return. Use **Alt + V** to switch from either window. A newly opened view starts with the same folder choices and its own preview. Returning to an open view preserves its scan, selections, zoom and edits. You can close either window independently. From a Windows checkout with the trial dependencies installed, `python card_desk.py` starts in Classic. The bundled trial starts in WebGL by default, or in Classic with `--classic`.

Use `python run_card_desk.py --webgl --check` for both renderer interaction checks. Use `python run_card_desk.py --webgl --build` for a smoke-tested standalone Windows trial.

To bundle the trial directly on Windows with PyInstaller installed, run the following from the checkout. Keep the generated executable and its `_internal` folder together. The machine running it needs the Microsoft Edge WebView2 Runtime. Pass `--smoke-test` to exercise the embedded charts, scan a temporary card, and check thumbnail loading and keyboard selection.

```powershell
python -m PyInstaller --windowed --onedir --paths . --name "Card Desk WebGL Trial" --manifest packaging/windows.manifest --add-data "prototypes/gpu_preview.html:prototypes" --add-data "prototypes/web_desktop.html:prototypes" prototypes/web_desktop.py
```

Set `VERSION` in `updates.py`, commit, tag the commit `vX.Y.Z`, and push the tag. The release workflow builds Windows x64, macOS arm64, and macOS x64, installs each package, smoke-tests the installed app, and publishes all three assets. Creating a new tag from the release page also triggers the tag push. To rebuild a previously tagged version with a newer packaging recipe, use Run workflow and enter its existing version tag. Leave the tag empty in Run workflow to build and test both installed views from the selected branch. This run only uploads test artifacts. Branch pushes and pull requests do not run release CI.
