from ldr.cli import _fingerprint_status


def test_normalization_result_explains_the_run_dependent_work_count():
    result=_fingerprint_status([{'fingerprint':{'tmp_normalized':7,'cost':{}}}])
    assert result['tmp_normalized']==7
    note=result['tmp_normalized_note']
    assert 'run-dependent work counter' in note
    assert 'occurrences' in note
    assert 'varies between runs of the same program' in note
