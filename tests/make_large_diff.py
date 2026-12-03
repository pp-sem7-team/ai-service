"""Генерирует синтетические unified diff заданного размера для калибровки лимита raw_diff.

Запуск:  python tests/make_large_diff.py 50 100 150
Создаёт tests/fixtures/diffs/large_synthetic_<N>kb.diff (папка в .gitignore).
Каждый файл в диффе добавляет три функции (~2 КБ) — это даёт много отдельных пунктов
анализа, поэтому проверяется не только размер входа, но и переполнение вывода модели.
"""
import os
import sys

OUT_DIR = os.path.join("tests", "fixtures", "diffs")


def make_file_diff(i: int) -> str:
    path = f"internal/pkg{i:03d}/service{i:03d}.go"
    funcs = []
    for j in range(3):
        funcs.append(
            f"+func Handle{i:03d}Op{j}(ctx context.Context, id string) (*Result{i:03d}, error) {{\n"
            f"+\tif id == \"\" {{\n"
            f"+\t\treturn nil, ErrEmptyID{i:03d}\n"
            f"+\t}}\n"
            f"+\titem, err := repo{i:03d}.Find(ctx, id)\n"
            f"+\tif err != nil {{\n"
            f"+\t\treturn nil, fmt.Errorf(\"find item %s: %w\", id, err)\n"
            f"+\t}}\n"
            f"+\tif !item.Active {{\n"
            f"+\t\treturn nil, ErrInactive{i:03d}\n"
            f"+\t}}\n"
            f"+\tres := &Result{i:03d}{{ID: item.ID, Name: item.Name, Op: {j}}}\n"
            f"+\tmetrics{i:03d}.Inc(\"op{j}\")\n"
            f"+\treturn res, nil\n"
            f"+}}\n"
            f"+\n"
        )
    body = "".join(funcs)
    n = body.count("\n")
    return (
        f"diff --git a/{path} b/{path}\n"
        f"new file mode 100644\n"
        f"--- /dev/null\n"
        f"+++ b/{path}\n"
        f"@@ -0,0 +1,{n} @@\n" + body
    )


def make_diff(target_kb: int) -> str:
    parts, size, i = [], 0, 1
    while size < target_kb * 1024:
        chunk = make_file_diff(i)
        parts.append(chunk)
        size += len(chunk.encode("utf-8"))
        i += 1
    return "".join(parts)


if __name__ == "__main__":
    sizes = [int(a) for a in sys.argv[1:]] or [50, 100, 150]
    os.makedirs(OUT_DIR, exist_ok=True)
    for kb in sizes:
        path = os.path.join(OUT_DIR, f"large_synthetic_{kb}kb.diff")
        text = make_diff(kb)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        print(f"{path}: {len(text.encode('utf-8'))} байт, файлов в диффе: {text.count('diff --git')}")
