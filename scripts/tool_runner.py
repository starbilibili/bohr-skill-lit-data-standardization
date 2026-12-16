from common import *


def main():
    p = parser()
    p.add_argument("action", choices=["head", "sha256", "wc"])
    p.add_argument("path")
    a = p.parse_args()
    inv = inventory(a.work)
    path = readable(safe_boundary(Path(inv["input"]), a.path))
    result = (
        sha(path)
        if a.action == "sha256"
        else path.stat().st_size
        if a.action == "wc"
        else decode(path.read_bytes()[:1900])[0][:480]
    )
    trace(a.work, "read_only", a.path, result)
    print(result)


if __name__ == "__main__":
    run(main)
