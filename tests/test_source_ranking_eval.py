from scripts.eval_source_ranking import candidate_duplicate_pairs, judge_evidence, validate_cases


def test_judge_requires_complete_evidence_and_expected_source():
    requirements = [[{"source": "report.docx", "text": "alpha evidence"},
                     {"source": "report.pdf", "text": "alpha evidence"}],
                    [{"source": "report.docx", "text": "beta evidence"}]]
    rows = [{"relative_path": "other.docx", "text": "alpha evidence beta evidence"},
            {"relative_path": "folder/report.pdf", "text": "alpha evidence"}]
    assert judge_evidence(rows, requirements) == "partial"
    rows.append({"relative_path": "report.docx", "text": "beta evidence"})
    assert judge_evidence(rows, requirements) == "direct"


def test_judge_rejects_partial_phrase_and_normalizes_whitespace():
    requirements = [[{"source": "report.docx", "text": "hello world"}]]
    assert judge_evidence([{"relative_path": "report.docx", "text": "hello"}], requirements) == "none"
    assert judge_evidence([{"relative_path": "report.docx", "text": "hello\n world"}], requirements) == "direct"


def test_validation_rejects_group_split_across_holdout():
    evidence = [[{"source": "a", "text": "evidence"}]]
    cases = [{"id": "a", "group": "fact", "split": "dev", "query": "a", "requirements": evidence},
             {"id": "b", "group": "fact", "split": "holdout", "query": "b", "requirements": evidence}]
    try:
        validate_cases(cases)
    except ValueError as exc:
        assert "group" in str(exc)
    else:
        raise AssertionError("a fact group must not span splits")


def test_unanswerable_case_not_scored_as_direct():
    assert judge_evidence([{"relative_path": "x", "text": "something"}], []) == "unjudged"


def test_duplicate_candidates_are_only_flags_not_evidence_judgments():
    text = "A detailed knowledge evidence paragraph with several words. " * 4
    rows = [{"text": text, "collection": "a"},
            {"text": text + "different detail", "collection": "a"},
            {"text": text, "collection": "b"},
            {"text": "short", "collection": "a"}]
    assert candidate_duplicate_pairs(rows) == [(1, 2)]
