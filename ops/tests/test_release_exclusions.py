"""ops/tests/test_release_exclusions.py — [phase-2.T2.4]

الغاية في سطر واحد: العقد بين make_release.sh وverify_release.sh حرفي —
كل استثناء يُضاف في أحدهما يقابله رفض في الآخر؛ إضافته في أحدهما وحده
يكسر عقد التحقق. هنا تحديدًا: وثائق المشغّل الداخلية (PHASE_*.md في
الجذر + docs/phases/*) لا تدخل حزمة تُسلَّم لزبون، بينما تبقى وثائق
الزبون (docs/customers/*) داخل الحزمة.
"""
from __future__ import annotations

import subprocess
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
MAKE_RELEASE = REPO / "scripts" / "make_release.sh"
VERIFY_RELEASE = REPO / "scripts" / "verify_release.sh"

_bash = subprocess.run(["which", "bash"], capture_output=True).returncode == 0


def _make_text() -> str:
    return MAKE_RELEASE.read_text(encoding="utf-8")


def _verify_text() -> str:
    return VERIFY_RELEASE.read_text(encoding="utf-8")


def test_both_scripts_carry_the_phase_docs_exclusion_together() -> None:
    """التكافؤ هو الفيصل: الاستثناء موجود في السكربتين معًا أو لا وجود له."""
    make = _make_text()
    verify = _verify_text()
    # make_release excludes both patterns …
    assert '"PHASE_*.md"' in make, (
        "[phase-2.T2.4] make_release.sh lost the PHASE_*.md exclusion"
    )
    assert '"docs/phases/*"' in make, (
        "[phase-2.T2.4] make_release.sh lost the docs/phases/* exclusion"
    )
    # … and verify_release refuses BOTH (the mirrored contract half)
    assert "PHASE_*.md" in verify, (
        "[phase-2.T2.4] verify_release.sh does not refuse PHASE_*.md — "
        "the make/verify exclusion contract is BROKEN"
    )
    assert "docs/phases/*" in verify, (
        "[phase-2.T2.4] verify_release.sh does not refuse docs/phases/* — "
        "the make/verify exclusion contract is BROKEN"
    )


def test_customer_docs_are_not_excluded() -> None:
    """docs/customers/* وثيقة موجهة للزبون — تبقى داخل الحزمة (الفحص يستهدف
    الأنماط التشغيلية فقط: قائمة -x المقتبسة وحقول case — لا سطور التعليقات)."""
    make = _make_text()
    # make_release: an exclusion would appear as a quoted -x pattern
    assert '"docs/customers' not in make, (
        "[phase-2.T2.4] make_release.sh must NOT exclude docs/customers/* "
        "(customer-facing docs ship in the release)"
    )
    # verify_release: a refusal would appear as a case-pattern line (ends
    # with ')'); comments and the closing summary echo are not patterns)
    verify = _verify_text()
    pattern_lines = [
        s for s in verify.splitlines()
        if s.rstrip().endswith(")") and not s.strip().startswith("#")
    ]
    offenders = [s for s in pattern_lines if "docs/customers" in s]
    assert not offenders, (
        f"[phase-2.T2.4] verify_release.sh must NOT refuse docs/customers/*: {offenders}"
    )


def test_make_release_actually_excludes_phase_docs(tmp_path: Path) -> None:
    """Functional: a built archive contains the customer appendix but NOT the
    internal phase docs."""
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "docs" / "phases").mkdir(parents=True)
    (repo / "docs" / "customers").mkdir(parents=True)
    (repo / "scripts" / "make_release.sh").write_text(_make_text(), encoding="utf-8")
    (repo / "PHASE_3_PILOT.md").write_text("internal work order\n", encoding="utf-8")
    (repo / "docs" / "phases" / "V4_EXECUTION_LOG.md").write_text(
        "internal execution log\n", encoding="utf-8")
    (repo / "docs" / "customers" / "APPENDIX_A_TELEGRAM_GUIDE.md").write_text(
        "customer-facing guide\n", encoding="utf-8")
    (repo / ".env.example").write_text("BOT_TOKEN=\n", encoding="utf-8")
    proc = subprocess.run(
        ["bash", str(repo / "scripts" / "make_release.sh"), "t24-test"],
        capture_output=True, text=True, timeout=60, cwd=str(repo))
    assert proc.returncode == 0, proc.stderr
    archive = tmp_path / "release_t24-test.zip"
    assert archive.is_file(), "make_release.sh built no archive"
    names = zipfile.ZipFile(archive).namelist()
    assert not any("PHASE_3_PILOT.md" in n for n in names), (
        "the internal work order SHIPPED in the release archive"
    )
    assert not any("docs/phases/" in n for n in names), (
        "the internal execution log SHIPPED in the release archive"
    )
    assert any("docs/customers/APPENDIX_A_TELEGRAM_GUIDE.md" in n for n in names), (
        "the customer-facing appendix must SHIP in the release archive"
    )
    assert any(n.endswith(".env.example") for n in names), (
        ".env.example must still ship (guarded re-add intact)"
    )


def test_verify_release_refuses_planted_phase_docs(tmp_path: Path) -> None:
    """Functional: a planted archive with internal phase docs is REFUSED for
    exactly those entries — while the customer appendix is not flagged."""
    archive = tmp_path / "dirty.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("PHASE_3_PILOT.md", "internal work order\n")
        zf.writestr("docs/phases/V4_EXECUTION_LOG.md", "internal execution log\n")
        zf.writestr("docs/customers/APPENDIX_A_TELEGRAM_GUIDE.md", "ok to ship\n")
    proc = subprocess.run(
        ["bash", str(VERIFY_RELEASE), str(archive)],
        capture_output=True, text=True, timeout=60)
    assert proc.returncode != 0, (
        "verify_release.sh accepted an archive carrying internal phase docs"
    )
    assert "PHASE_3_PILOT.md" in proc.stdout, (
        "the planted PHASE_*.md was not named as offending"
    )
    assert "docs/phases/V4_EXECUTION_LOG.md" in proc.stdout, (
        "the planted docs/phases/* entry was not named as offending"
    )
    assert "APPENDIX_A_TELEGRAM_GUIDE" not in proc.stdout, (
        "the customer-facing appendix must NOT be flagged as offending"
    )
