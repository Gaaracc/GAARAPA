"""Full-book lossless integrity audit for knowledge/cards, knowledge/cases, and manifest.yaml."""

from pathlib import Path
import ast
import re

ROOT = Path(__file__).resolve().parent.parent


def run_audit() -> None:
    manifest_text = (ROOT / "knowledge/manifest.yaml").read_text(encoding="utf-8")
    errors: list[str] = []

    def get_scalar(text: str, key: str) -> str | None:
        m = re.search(rf"^{key}:\s*(.+)$", text, re.M)
        return m.group(1).strip().strip('"') if m else None

    total_ch = int(get_scalar(manifest_text, "total_chapters") or 0)
    comp_ch = int(get_scalar(manifest_text, "completed_chapters") or 0)
    cov_pages = get_scalar(manifest_text, "covered_pages")

    if total_ch != 26 or comp_ch != 26 or cov_pages != "3-227":
        errors.append(f"Header mismatch: total={total_ch}, comp={comp_ch}, pages={cov_pages}")

    p_chap = manifest_text.index("chapters_progress:")
    p_cards = manifest_text.index("\ncards:")
    p_cases = manifest_text.index("\nvisual_cases:")

    chap_sec = manifest_text[p_chap:p_cards]
    cards_sec = manifest_text[p_cards:p_cases]
    cases_sec = manifest_text[p_cases:]

    chap_blocks = re.split(r"\n  - chapter:\s*", chap_sec)[1:]
    chap_card_ids: list[str] = []
    chap_case_ids: list[str] = []
    approved_ch = 0
    pending_ch = 0
    for blk in chap_blocks:
        st = re.search(r'status:\s*"([^"]+)"', blk).group(1)
        if st == "APPROVED":
            approved_ch += 1
        elif st == "PENDING_REVIEW":
            pending_ch += 1
        cids = ast.literal_eval(re.search(r"card_ids:\s*(\[.*?\])", blk).group(1))
        chap_card_ids.extend(cids)
        vcids = re.findall(r'- "(CASE-p\d+-fig\d+)"', blk)
        chap_case_ids.extend(vcids)

    if len(chap_blocks) != 26:
        errors.append(f"Expected 26 chapter blocks, got {len(chap_blocks)}")

    card_blocks = re.split(r"\n  - card_id:\s*", cards_sec)[1:]
    manifest_cards: dict[str, dict] = {}
    for blk in card_blocks:
        cid = blk.splitlines()[0].strip().strip('"')
        m_file = re.search(r'file:\s*"([^"]+)"', blk).group(1)
        m_pages = ast.literal_eval(re.search(r"source_pages:\s*(\[.*?\])", blk).group(1))
        m_role = re.search(r'role:\s*"([^"]+)"', blk).group(1)
        m_traps = ast.literal_eval(re.search(r"pair_with_traps:\s*(\[.*?\])", blk).group(1))
        m_vcs = ast.literal_eval(re.search(r"visual_cases:\s*(\[.*?\])", blk).group(1))
        manifest_cards[cid] = {
            "file": m_file,
            "source_pages": m_pages,
            "role": m_role,
            "pair_with_traps": m_traps,
            "visual_cases": m_vcs,
        }

    manifest_cases = set(re.findall(r'case_id:\s*"([^"]+)"', cases_sec))

    cards_dir = ROOT / "knowledge/cards"
    cases_dir = ROOT / "knowledge/cases"

    disk_cards = sorted(p.name for p in cards_dir.glob("CARD-*.md"))
    disk_pngs = sorted(p.stem for p in cases_dir.glob("CASE-*.png"))
    disk_case_mds = sorted(p.stem for p in cases_dir.glob("CASE-*.md"))
    manifest_card_files = sorted(Path(c["file"]).name for c in manifest_cards.values())

    if disk_cards != manifest_card_files:
        errors.append(f"Disk cards vs manifest mismatch: {set(disk_cards) ^ set(manifest_card_files)}")
    if disk_pngs != sorted(manifest_cases):
        errors.append(f"Disk PNGs vs manifest mismatch: {set(disk_pngs) ^ manifest_cases}")
    if disk_case_mds != sorted(manifest_cases):
        errors.append(f"Disk case MDs vs manifest mismatch: {set(disk_case_mds) ^ manifest_cases}")
    if sorted(chap_card_ids) != sorted(manifest_cards.keys()):
        errors.append(f"chapters_progress card_ids mismatch: {set(chap_card_ids) ^ set(manifest_cards.keys())}")
    if sorted(chap_case_ids) != sorted(manifest_cases):
        errors.append(f"chapters_progress visual_case_ids mismatch: {set(chap_case_ids) ^ manifest_cases}")

    covered_pages: set[int] = set()
    role_counts: dict[str, int] = {}
    total_card_bytes = 0
    req_sections = ["## 1.", "## 2.", "## 3.", "## 4.", "## 5.", "## 6."]

    def parse_list(val: str) -> list[str]:
        s = val.strip()
        if s == "[]":
            return []
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [x.strip().strip('"').strip("'") for x in inner.split(",")]

    for cid, m in manifest_cards.items():
        p = ROOT / m["file"]
        text = p.read_text(encoding="utf-8")
        total_card_bytes += p.stat().st_size

        fm_match = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n", text, re.S)
        if not fm_match:
            errors.append(f"{cid}: missing YAML frontmatter")
            continue
        fm_text = fm_match.group(1)
        fm_cid = re.search(r"^card_id:\s*(.+)$", fm_text, re.M).group(1).strip().strip('"')
        fm_role = re.search(r"^role:\s*(.+)$", fm_text, re.M).group(1).strip().strip('"')
        fm_pages = [int(x) for x in parse_list(re.search(r"^source_pages:\s*(.+)$", fm_text, re.M).group(1))]
        fm_traps = parse_list(re.search(r"^pair_with_traps:\s*(.+)$", fm_text, re.M).group(1))
        fm_vcs = parse_list(re.search(r"^visual_cases:\s*(.+)$", fm_text, re.M).group(1))

        if fm_cid != cid:
            errors.append(f"{cid}: fm card_id mismatch ({fm_cid})")
        if fm_role != m["role"]:
            errors.append(f"{cid}: role mismatch fm={fm_role} manifest={m['role']}")
        if fm_pages != m["source_pages"]:
            errors.append(f"{cid}: source_pages mismatch fm={fm_pages} manifest={m['source_pages']}")
        if fm_traps != m["pair_with_traps"]:
            errors.append(f"{cid}: pair_with_traps mismatch fm={fm_traps} manifest={m['pair_with_traps']}")
        if fm_vcs != m["visual_cases"]:
            errors.append(f"{cid}: visual_cases mismatch fm={fm_vcs} manifest={m['visual_cases']}")

        role = m["role"]
        role_counts[role] = role_counts.get(role, 0) + 1
        if role not in ("ENTRY_PLAYBOOK", "DISCRIMINATOR", "TRAP_WARNING"):
            errors.append(f"{cid}: invalid role {role}")
        if role == "ENTRY_PLAYBOOK" and not m["pair_with_traps"]:
            errors.append(f"{cid}: ENTRY_PLAYBOOK missing pair_with_traps")
        for trap_id in m["pair_with_traps"]:
            if trap_id not in manifest_cards:
                errors.append(f"{cid}: pair_with_traps references unknown card {trap_id}")
        for vc in m["visual_cases"]:
            if vc not in manifest_cases:
                errors.append(f"{cid}: visual_cases references unknown case {vc}")
        for sec in req_sections:
            if sec not in text:
                errors.append(f"{cid}: missing section {sec}")
        for pg in m["source_pages"]:
            covered_pages.add(pg)

    expected_pages = set(range(3, 228))
    missing_pages = sorted(expected_pages - covered_pages)
    extra_pages = sorted(covered_pages - expected_pages)
    if missing_pages:
        errors.append(f"Missing pages in 3..227: {missing_pages}")
    if extra_pages:
        errors.append(f"Unexpected pages outside 3..227: {extra_pages}")

    backlog_text = (ROOT / "knowledge/code_compilation_backlog.md").read_text(encoding="utf-8")
    code_ids = re.findall(r"`(CODE-\d+-\d+)`", backlog_text)

    if errors:
        print("AUDIT_FAILED:")
        for e in errors:
            print("  -", e)
        raise SystemExit(1)

    print("FULL_BOOK_AUDIT_PASSED")
    print(f"Chapters: {len(chap_blocks)} / {total_ch} (APPROVED={approved_ch}, PENDING_REVIEW={pending_ch})")
    print(f"Pages covered: {min(covered_pages)}..{max(covered_pages)} ({len(covered_pages)} / 225, zero gaps)")
    print(
        f"Total atomic cards: {len(manifest_cards)} "
        f"({total_card_bytes:,} bytes, avg {total_card_bytes // len(manifest_cards):,} bytes/card)"
    )
    print(f"Role breakdown: {role_counts}")
    print(f"Total visual cases: {len(manifest_cases)} PNGs + {len(disk_case_mds)} companion MDs")
    print(f"Code compilation backlog items: {len(code_ids)} unique={len(set(code_ids))}")


if __name__ == "__main__":
    run_audit()
