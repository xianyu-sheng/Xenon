from evals.xenonbench import run_pilot


def test_path_match_cannot_distinguish_comment_from_requested_edit():
    report = run_pilot()
    assert report["mismatches"] == []
    cases = {case["id"]: case for case in report["cases"]}
    assert (
        cases["comment_only"]["path_verdict"]
        == cases["exact_edit"]["path_verdict"]
        == "verified"
    )
    assert not cases["comment_only"]["reference_content_matches"]
    assert cases["exact_edit"]["reference_content_matches"]
    assert cases["unchanged"]["path_verdict"] == "contradicted"
