import os
import tempfile

# Must run before any test module imports marginguard.main / marginguard.config,
# so the app never touches the real dev DB file that `docker compose up` writes to.
_tmp_dir = tempfile.mkdtemp(prefix="marginguard-test-")
os.environ.setdefault("DATABASE_URL", f"sqlite:///{_tmp_dir}/test.db")
