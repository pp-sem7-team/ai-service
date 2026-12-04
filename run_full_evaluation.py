"""Прогон всего пайплайна (diff -> structured_changes -> commit -> PR) на реальных диффах.

Использует те же функции и промпты, что и сервис (app.services.llm), поэтому результат
отражает фактический формат ответов. Кладёт:
  - evaluation_report.txt   — читаемый отчёт;
  - evaluation_results.json — машинный вывод, из него берутся примеры для AI_OUTPUT.md.

Диффы берутся из tests/fixtures/diffs/*.diff (папка в .gitignore) или из diffs/*.diff.
Многоэтапные ветки для задачи 3 — из tests/fixtures/branches/*.json
({"branch_name": ..., "changes": [{sequence_number, structured_changes, commit|null}]}).
Расход токенов по каждому запросу печатается логгером ai_service.llm.
"""
import glob
import json
import logging
import os
import time

from app.schemas import BranchChange, CommitInfo
from app.services.llm import analyze_git_diff, generate_commit_message, generate_pull_request
from app.validation import commit_header

REPORT_FILE = "evaluation_report.txt"
RESULTS_FILE = "evaluation_results.json"
# Пауза между запросами. Повторы по 429 теперь делает сам сервис (с учётом retry-after),
# но на бесплатном тарифе Groq (OTPM 1000) лучше не подряд: EVAL_PAUSE_SECONDS=10 и больше.
PAUSE_SECONDS = float(os.environ.get("EVAL_PAUSE_SECONDS", "10"))



class _ReportHandler(logging.Handler):
    """Складывает записи логгера ai_service.llm (расход токенов) в общий отчёт."""

    def __init__(self, log):
        super().__init__(level=logging.INFO)
        self._log = log

    def emit(self, record):
        self._log(f"      {record.getMessage()}")


def find_diffs() -> list:
    for pattern in ("tests/fixtures/diffs/*.diff", "diffs/*.diff"):
        files = sorted(glob.glob(pattern))
        if files:
            return files
    return []


def evaluate_branches(log) -> list:
    """Задача 3 на многоэтапных ветках: порядок этапов, слияние повторов, коммит = null."""
    out = []
    for path in sorted(glob.glob("tests/fixtures/branches/*.json")):
        name = os.path.basename(path)
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        log(f"\n[branch] {name}")
        entry = {"file": name, "pull_request": None, "error": None}
        try:
            stages = [BranchChange(**c) for c in data["changes"]]
            t = time.time()
            pr = generate_pull_request(data["branch_name"], stages)
            entry["pull_request"] = pr.model_dump(mode="json")
            log(f"  pull_request OK ({time.time() - t:.1f}s): {pr.title}")
            log(pr.description)
        except Exception as e:
            entry["error"] = str(e)
            log(f"  pull_request FAILED: {e}")
        out.append(entry)
        time.sleep(PAUSE_SECONDS)
    return out


def evaluate_all_diffs():
    diff_files = find_diffs()
    if not diff_files:
        print("Ошибка: не найдены файлы *.diff в tests/fixtures/diffs/ или diffs/")
        return

    report, results = [], []

    def log(text: str = ""):
        print(text)
        report.append(text)

    llm_logger = logging.getLogger("ai_service.llm")
    llm_logger.setLevel(logging.INFO)
    llm_logger.propagate = False
    llm_logger.addHandler(_ReportHandler(log))

    log(f"Найдено файлов: {len(diff_files)}")
    log("=" * 60)

    for idx, path in enumerate(diff_files, 1):
        name = os.path.basename(path)
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            raw_diff = f.read()

        log(f"\n[{idx}/{len(diff_files)}] {name}  ({len(raw_diff.encode('utf-8'))} байт)")
        log("-" * 60)
        entry = {"file": name, "analysis": None, "commit": None, "pull_request": None, "errors": {}}

        # 1. Анализ diff
        changes = None
        try:
            t = time.time()
            changes = analyze_git_diff(raw_diff)
            entry["analysis"] = [c.model_dump(mode="json") for c in changes]
            log(f"  analysis OK ({time.time() - t:.1f}s): {len(changes)} пунктов")
            for c in changes:
                log(f"    - [{c.action.value}] {c.entity_type.value} {c.entity_name} ({c.file}): {c.text}")
        except Exception as e:
            entry["errors"]["analysis"] = str(e)
            log(f"  analysis FAILED: {e}")
        time.sleep(PAUSE_SECONDS)

        # 2. Коммит (только если анализ успешен — как в контракте)
        commit = None
        if changes:
            try:
                t = time.time()
                commit = generate_commit_message(changes)
                entry["commit"] = commit.model_dump(mode="json")
                header = commit_header(commit.type.value, commit.scope, commit.message)
                log(f"  commit OK ({time.time() - t:.1f}s): {header}  [{len(header)} симв.]")
            except Exception as e:
                entry["errors"]["commit"] = str(e)
                log(f"  commit FAILED: {e}")
            time.sleep(PAUSE_SECONDS)

            # 3. PR из одного этапа (для многоэтапной ветки добавьте файлы в один прогон)
            try:
                t = time.time()
                stage = BranchChange(
                    sequence_number=1,
                    structured_changes=changes,
                    commit=CommitInfo(**commit.model_dump()) if commit else None,
                )
                pr = generate_pull_request(f"feature/{os.path.splitext(name)[0]}", [stage])
                entry["pull_request"] = pr.model_dump(mode="json")
                log(f"  pull_request OK ({time.time() - t:.1f}s): {pr.title}")
                log(pr.description)
            except Exception as e:
                entry["errors"]["pull_request"] = str(e)
                log(f"  pull_request FAILED: {e}")
            time.sleep(PAUSE_SECONDS)

        results.append(entry)
        log("=" * 60)

    ok = sum(1 for r in results if not r["errors"])
    log(f"\nИтого по диффам: без ошибок {ok} из {len(results)}")

    branch_results = evaluate_branches(log)

    with open(REPORT_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(report))
    with open(RESULTS_FILE, "w", encoding="utf-8") as f:
        json.dump({"diffs": results, "branches": branch_results}, f, ensure_ascii=False, indent=2)
    print(f"\nСохранено: {REPORT_FILE}, {RESULTS_FILE}")


if __name__ == "__main__":
    evaluate_all_diffs()
