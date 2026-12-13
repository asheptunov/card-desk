import errno
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from card_desk import Item, copy_verified, date_taken, digest, publish
from diagnostics import record_error


class DiagnosticTests(unittest.TestCase):
    def test_new_file_id_requires_stable_matching_reread(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            source = folder / "photo.arw"
            source.write_bytes(b"photo")
            stamp = source.stat().st_mtime_ns
            item = Item(source, 5, stamp, None, "")
            for scenario in ("matches", "differs", "unstable", "unreadable"):
                with self.subTest(scenario=scenario):
                    destination = folder / scenario
                    destination.mkdir()
                    target = destination / source.name
                    cache = Mock()

                    def new_id(*args):
                        result = publish(*args)
                        replacement = destination / "replacement"
                        replacement.write_bytes(b"other" if scenario == "differs" else b"photo")
                        os.utime(replacement, ns=(stamp, stamp))
                        replacement.replace(target)
                        return result

                    def reread(path, *args):
                        if path == target and scenario == "unreadable":
                            raise PermissionError("read denied")
                        sha = digest(path, *args)
                        if path == target and scenario == "unstable":
                            os.utime(target, ns=(stamp, stamp - 10_000_000_000))
                        return sha

                    with patch("card_desk.publish", new_id), patch("card_desk.digest", side_effect=reread) as reads:
                        if scenario == "matches":
                            self.assertEqual(copy_verified(item, destination, cache=cache), (digest(source), target, True))
                            cache.remember_verified.assert_called_with(target, target.stat(), digest(source))
                        else:
                            with self.assertRaisesRegex(OSError, "Published file changed"):
                                copy_verified(item, destination, cache=cache)
                            self.assertEqual(cache.remember_verified.call_count, 1)
                        self.assertEqual(reads.call_args.args[0], target)

    def test_published_file_report_records_metadata_and_content(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            source = folder / "photo.arw"
            source.write_bytes(b"photo")
            stamp = source.stat().st_mtime_ns
            item = Item(source, 5, stamp, None, "")

            for scenario in ("matches", "differs", "unreadable"):
                with self.subTest(scenario=scenario):
                    destination = folder / scenario
                    destination.mkdir()

                    def change_after_publish(*args):
                        target, created, verified = publish(*args)
                        if scenario == "differs":
                            target.write_bytes(b"other")
                        os.utime(target, ns=(stamp, stamp - 10_000_000_000))
                        return target, created, verified

                    def read_hash(path, *args):
                        if scenario == "unreadable" and path == destination / source.name:
                            raise PermissionError("read denied")
                        return digest(path, *args)

                    with patch("card_desk.publish", change_after_publish), patch("card_desk.digest", read_hash):
                        try:
                            copy_verified(item, destination, cache=Mock())
                        except OSError as error:
                            summary, path = record_error(error, "Import", folder=folder)
                        else:
                            self.fail("Import accepted a changed timestamp")
                    report = path.read_text(encoding="utf-8")
                    self.assertIn("Published file changed", summary)
                    self.assertNotIn("st_mtime_ns", summary)
                    self.assertRegex(report, r"st_mtime_ns: temporary=\d+, published=\d+ \(changed\)")
                    self.assertIn("st_size: temporary=5, published=5", report)
                    if scenario == "unreadable":
                        self.assertIn("Published SHA-256 unavailable: read denied", report)
                    else:
                        self.assertRegex(report, rf"Published SHA-256 on reread: [0-9a-f]{{64}} \({scenario}\)")

    def test_errno_without_filename_preserves_context_and_traceback(self):
        with tempfile.TemporaryDirectory() as temp:
            directory=Path(temp)
            photo=directory/"shot.arw"
            with patch.object(Path,"open",side_effect=OSError(errno.EINVAL,"Invalid argument")):
                try:
                    date_taken(photo)
                except OSError as error:
                    failure=error
            summary,path=record_error(failure,"Preview",card=temp,progress="Reading capture times",folder=directory)
            report=path.read_text(encoding="utf-8")
            self.assertIn(str(photo),summary)
            for value in ("Traceback", "date_taken", "Errno 22", temp, "Reading capture times"):
                self.assertIn(value,report)

    def test_unwritable_location_keeps_error_visible(self):
        with tempfile.TemporaryDirectory() as temp:
            file=Path(temp)/"file"
            file.touch()
            summary,path=record_error(ValueError("original error"),"Import",folder=file/"logs")
            self.assertIsNone(path)
            self.assertIn("original error",summary)
