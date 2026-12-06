# Card Desk

Card Desk copies camera originals into shoot folders on an external drive. It reads capture times across DCIM folders and Sony video folders, checks previously staged and archived files by SHA-256, and verifies each copy before publishing it.

## Install

Download the [latest release](https://github.com/asheptunov/card-desk/releases/latest). Choose the Windows x64 installer or the macOS package for Apple Silicon (arm64) or Intel (x64). Python and Tk are bundled. Windows installs to your user account and adds a Start menu shortcut. macOS installs Card Desk in your home Applications folder. The first-release installers are unsigned by a commercial publisher and the macOS packages are unnotarized.

## Import

1. Select the card root and an external library containing `Photos` or `Photos to cull`.
2. Choose **Preview card**. Name each date group, reuse a staged folder, or split a day into shoots.
3. Choose **Import to Brick**. New files go under `Photos to cull`. Preview subsequent cards against the same library.

Card Desk keeps the originals on the card. Its SQLite history on the library drive remembers confirmed imports, including files later culled. A history match means a file was imported previously. It does not verify the current health or existence of a backup. An interrupted import can be resumed by previewing again. A sudden shutdown may leave a hidden partial file in the staging folder.

Imports reserve 1 GiB of free space. Enable partial import to take captures that fit and defer the rest. Recognized companion files are planned together. Filename collisions preserve different contents, and date grouping uses file modification time when capture metadata is unavailable.

## Comparison cache

Previews reuse completed SHA-256 checksums from a local cache on this computer, including checksums from an interrupted preview. Each scan inventories both drives again. A cache hit requires matching file identity, size, timestamps, and short samples from the beginning, middle, and end. An edit that preserves all of these can evade cache invalidation. Choose **Clear comparison cache**, then **Preview card**, to force fresh hashes. Clearing the cache preserves your photos and Brick's confirmed import history. New copies still receive full read-back verification.

## Updates

Installed copies check the latest stable release on startup if a day has passed since the last successful check, and periodically while open. **Updates → Check for Updates Now** checks immediately. A newer installer for your platform is downloaded in the background, checked against GitHub's published SHA-256 digest, and installed when you quit. Choose **Restart to update** to install immediately and reopen Card Desk automatically. The button becomes available once any active operation finishes. Disable automatic updates in the same menu. The check sends GitHub an HTTPS request, with no card paths or photo contents.

## Error reports

Failed previews, imports, and interface callbacks save a local report. Use **Error reports…** to find the ten most recent reports, or open the new report from the error dialog. Reports include the traceback, selected paths, and available file and progress context. They stay on your computer unless you choose to share one.

## Development and releases

Run `python card_desk.py` with Python 3.12 and Tk. Source checkouts leave updates to the developer. Run `python -m unittest discover -s tests` for the offline tests.

Set `VERSION` in `updates.py`, commit, tag the commit `vX.Y.Z`, and push the tag. The release workflow builds Windows x64, macOS arm64, and macOS x64, installs each package, smoke-tests the installed app, and publishes all three assets. Creating a new tag from the release page also triggers the tag push. To rebuild a previously tagged version with a newer packaging recipe, use Run workflow and enter its existing version tag. Branch pushes and pull requests do not run release CI.
