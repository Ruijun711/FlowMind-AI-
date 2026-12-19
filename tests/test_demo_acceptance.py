import importlib.util
from pathlib import Path


def test_acceptance_demo_passes_every_check(capsys):
    # The owner uses this script to accept FM-02 to FM-04; keep it in step with the app.
    path = Path(__file__).resolve().parents[1] / "scripts" / "demo_acceptance.py"
    spec = importlib.util.spec_from_file_location("demo_acceptance", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.main() == 0
    output = capsys.readouterr().out
    assert "共 17 項檢查：17 項符合，0 項不符合。" in output
