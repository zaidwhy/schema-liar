from importlib.util import find_spec


def pytest_report_header():
    if find_spec("xgrammar") is None:
        return "xgrammar is not installed, so its verdicts are checked against its recorded answers only"
    return "xgrammar is installed, so its recorded answers are asked for again"
