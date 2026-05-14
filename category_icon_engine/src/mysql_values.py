"""Parse a single MySQL INSERT VALUES tuple (quoted strings, NULL, '')."""


def split_mysql_row_values(inner: str) -> list[str | None]:
    inner = inner.strip()
    out: list[str | None] = []
    i = 0
    n = len(inner)
    while i < n:
        while i < n and inner[i] in " \t\r\n":
            i += 1
        if i >= n:
            break
        if inner.startswith("NULL", i) and (i + 4 >= n or inner[i + 4] in ",)"):
            out.append(None)
            i += 4
            while i < n and inner[i] in " \t":
                i += 1
            if i < n and inner[i] == ",":
                i += 1
            continue
        if inner[i] == "'":
            i += 1
            buf: list[str] = []
            while i < n:
                # mysqldump: \' внутри строки; в чистом SQL ещё бывает ''
                if inner[i] == "\\" and i + 1 < n:
                    buf.append(inner[i + 1])
                    i += 2
                    continue
                if inner[i] == "'":
                    if i + 1 < n and inner[i + 1] == "'":
                        buf.append("'")
                        i += 2
                        continue
                    i += 1
                    break
                buf.append(inner[i])
                i += 1
            out.append("".join(buf))
            while i < n and inner[i] in " \t":
                i += 1
            if i < n and inner[i] == ",":
                i += 1
            continue
        raise ValueError(f"Unexpected token at {i}: {inner[i : i + 20]!r}")
    return out
