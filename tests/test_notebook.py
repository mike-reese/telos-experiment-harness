import json
import sys

import nbformat
from conftest import ROOT
from jupyter_client.kernelspec import KernelSpecManager
from nbclient import NotebookClient


def test_notebook_from_clean_kernel(tmp_path, monkeypatch):
    kernel_dir = tmp_path / "kernel"
    kernel_dir.mkdir()
    (kernel_dir / "kernel.json").write_text(
        json.dumps(
            {
                "argv": [sys.executable, "-m", "ipykernel_launcher", "-f", "{connection_file}"],
                "display_name": "Harness test",
                "language": "python",
            }
        )
    )
    manager = KernelSpecManager(kernel_dirs=[str(tmp_path / "kernels")])
    manager.install_kernel_spec(str(kernel_dir), kernel_name="harness-test", prefix=str(tmp_path))
    # Keep kernel registration and artifacts entirely in this test's directory.
    monkeypatch.setenv("JUPYTER_PATH", str(tmp_path / "share/jupyter"))
    monkeypatch.setenv("TELOS_ARTIFACT_ROOT", str(tmp_path / "runs"))
    notebook = nbformat.read(ROOT / "notebooks/00_infrastructure_smoke_test.ipynb", as_version=4)
    nbformat.validate(notebook)
    executed = NotebookClient(
        notebook,
        timeout=90,
        kernel_name="harness-test",
        resources={"metadata": {"path": str(ROOT / "notebooks")}},
    ).execute()
    assert all(
        cell.execution_count is not None for cell in executed.cells if cell.cell_type == "code"
    )
    summaries = list((tmp_path / "runs").glob("*/**/summary.json"))
    assert len(summaries) == 1
    assert json.loads(summaries[0].read_text())["acceptance_passed"] is True
