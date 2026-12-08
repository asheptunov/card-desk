# Card Desk

Card Desk copies camera originals into shoot folders on an external drive. It reads capture times across DCIM folders and Sony video folders, checks previously staged and archived files by SHA-256, and verifies each copy before publishing it.

## Install

Download the [latest release](https://github.com/asheptunov/card-desk/releases/latest). Choose the Windows x64 installer or the macOS package for Apple Silicon (arm64) or Intel (x64). Python and Tk are bundled. Windows installs to your user account and adds a Start menu shortcut. macOS installs Card Desk in your home Applications folder. The first-release installers are unsigned by a commercial publisher and the macOS packages are unnotarized.

## Import

1. Choose **Source** (the card or folder to read) and **Destination** (the library folder to import into). Card Desk remembers both on this computer. If a location is unavailable, reconnect it or choose a replacement.
2. Choose **Preview source**. Name each date group, reuse a staged folder, or split a day into shoots.
3. Choose **Import to destination**. New files go under `Photos to cull`. Preview subsequent cards against the same library.

Card Desk keeps the originals on the card. Its SQLite history on the library drive remembers confirmed imports, including files later culled. A history match means a file was imported previously. It does not verify the current health or existence of a backup. An interrupted import can be resumed by previewing again. A sudden shutdown may leave a hidden partial file in the staging folder.

In **Settings**, choose which source subfolders to scan (or enter `.` for the whole source), the staging and optional archive folders relative to the destination, recognized media and sidecar extensions, and the free-space reserve. The defaults use common camera folders, `Photos to cull` for staging, `Photos` for the archive, and a 1 GiB reserve. An empty destination works too. Enable partial import to take captures that fit and defer the rest. Recognized companion files are planned together. Filename collisions preserve different contents, and date grouping uses file modification time when capture metadata is unavailable.

### Search progress during preview

“Searching Photos” counts files as Card Desk lists the destination archive. The count starts again for the staging folder. The number of files in each tree becomes known only when the search finishes. For example, in a test with 1 MiB of photo data, one archive held a single file and another held 256 files. The second search reported 100 and 200 files found while the first finished before the first count update.

Drive fullness includes files outside those folders. Even within one folder, listing a large video takes one directory entry, just like listing a small photo. Dividing file sizes by used drive space therefore cannot tell how much search work remains. A previous preview's count could give a rough estimate for a stable library, but adding or removing a shoot can invalidate it. Counting first would require a second walk and leave the first walk with the same unknown total.

For a single-pass preview, the files-found count is the available measure during search. Once the source inventory is ready, Card Desk can show progress against a known file count and estimate time from the recent processing rate. Source preparation also overlaps the destination search, and the amount of duplicate checking depends on the matches found. Averaging the stage percentages would therefore give an unreliable estimate of time remaining for the whole preview.

## Review shoots

After a preview, the **Timeline** shows capture density and the proposed shoot windows. Pick a date, select a capture and zoom in to inspect a crowded stretch. Use Alt + ← / → to browse files. Turn on **Show photo thumbnails on shoots** in **Settings** for a representative photo per shoot. Zoom in to reveal more photos, then select a photo and choose **Split shoot** to start a new shoot at that file. Darker intervals contain more captures. The **Show** menu includes source folder and file type, plus camera, lens and approximate coordinates when available in the photo header. Locations are rounded to two decimal places and processed locally.

Source and destination folders appear together above the timeline. Each outline encloses one folder. The flat ends of the bands show file counts. Hover anywhere along a band or over a section without a connection to see its count and status. Colored bands follow files to copy, and gray bands connect files already found in a shoot folder. Gray sections that end at a folder represent other existing files or source matches with no known shoot. Sand-colored sections show unsupported files. Hover over a folder heading to trace its bands, or over a band to see its endpoints. Click a heading or band to keep it selected and inspect its files. Click the map background or press Esc while the map has focus to clear the selection. With animations enabled, a pulse travels across the selected bands every five seconds. With the selection cleared, it follows all files to copy. Small bands have a minimum thickness so they remain easy to select. With a folder heading focused, use the up and down arrows to preview its bands and Enter to select. **Zoom to selection** fits those captures. **Clear selection** shows the full plan again.

Use **Shoot actions → Change folder** to give the selected files a new folder or add them to another shoot. **Browse files** shows the source selection. **View contents** opens files already in an existing destination or the incoming files for a new one. Supported photos and embedded camera previews open inside Card Desk. **Open file** uses the usual app for that file type.

## Comparison cache

Previews reuse completed SHA-256 checksums from a local cache on this computer, including checksums from an interrupted preview. Each scan inventories both drives again. A cache hit requires matching file identity, size, timestamps, and short samples from the beginning, middle, and end. An edit that preserves all of these can evade cache invalidation. Choose **Settings → Clear cache**, then **Preview source**, to force fresh hashes. Clearing the cache preserves your photos and the destination’s confirmed import history. New copies still receive full read-back verification.

## Updates

Installed copies check the latest stable release on startup if a day has passed since the last successful check, and periodically while open. **Updates → Check for Updates Now** checks immediately. A newer installer for your platform is downloaded in the background, checked against GitHub's published SHA-256 digest, and installed when you quit. Choose **Restart to apply update** to install immediately and reopen Card Desk automatically. The button becomes available once any active operation finishes. Disable automatic updates in the same menu. Update checks send your IP address and Card Desk version to GitHub. Downloads also identify the installer for your computer.

## Error reports

Failed previews, imports, and interface callbacks save a local report. Use **Settings → Error reports…** to find the ten most recent reports, or open the new report from the error dialog. Reports include the traceback, selected paths, and available file and progress context. They stay on your computer unless you choose to share one.

## Development and releases

Run `python card_desk.py` with Python 3.12 and Tk. Install Pillow for antialiased ribbons and image previews. Source checkouts leave updates to the developer. Run `python -m unittest discover -s tests` for the offline tests.

To test hover performance with 6,000 sample captures and 144 ribbons, run `python -m prototypes.hover_benchmark`. Add `--interactive` to explore the same sample in Card Desk. Open [the WebGL prototype](prototypes/gpu_preview.html) locally in a browser to compare the linked charts. **Measure hover** times input handling, GPU drawing and the interval between animation callbacks. A separate pass waits for a rendered pixel to come back from the GPU.

To compare a real card, run `python -m prototypes.gpu_preview`, preview the source, then choose **Open GPU preview**. This opens a read-only snapshot of the chart in your browser. Folder names, counts and capture times go into a local temporary file that Card Desk removes when the prototype launcher closes.

Set `VERSION` in `updates.py`, commit, tag the commit `vX.Y.Z`, and push the tag. The release workflow builds Windows x64, macOS arm64, and macOS x64, installs each package, smoke-tests the installed app, and publishes all three assets. Creating a new tag from the release page also triggers the tag push. To rebuild a previously tagged version with a newer packaging recipe, use Run workflow and enter its existing version tag. Branch pushes and pull requests do not run release CI.
