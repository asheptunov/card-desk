import errno
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from card_desk import date_taken
from diagnostics import record_error


class DiagnosticTests(unittest.TestCase):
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
