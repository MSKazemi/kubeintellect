from pathlib import Path

import yaml

CHART = Path(__file__).resolve().parents[1] / "deploy" / "helm" / "kubeintellect"


def test_the_chart_default_is_off_and_reaches_the_pod():
    assert (
        yaml.safe_load((CHART / "values.yaml").read_text(encoding="utf-8"))[
            "webConsole"
        ]["enabled"]
        is False
    )
    template = (CHART / "templates" / "configmap.yaml").read_text(encoding="utf-8")
    assert "WEB_CONSOLE_ENABLED:" in template and ".Values.webConsole" in template
