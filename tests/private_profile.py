"""Import this in any test that opens the main window: it points the user's profile folder
at an empty one, so a test can never read or change who the user's real family is."""
import atexit
import os
import shutil
import tempfile

_folder = tempfile.mkdtemp(prefix="photobrain-test-profile-")
os.environ["LOCALAPPDATA"] = _folder
atexit.register(shutil.rmtree, _folder, ignore_errors=True)
