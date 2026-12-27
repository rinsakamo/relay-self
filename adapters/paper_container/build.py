"""Offline compile against the explicitly pinned Paper 1.21.8 build 60 archives."""
from argparse import ArgumentParser
from hashlib import file_digest, sha256
from os import pathsep
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parent
OUTER = "8de7c52c3b02403503d16fac58003f1efef7dd7a0256786843927fa92ee57f1e"
INNER = "c64fb7dbc95cd15aa0b7460a5b1e117eef5ee91c4e6fa7a8f1fe6487b6c31507"


def verified(path, expected):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest() == expected


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("paperclip", type=Path)
    parser.add_argument("server", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    if not (verified(args.paperclip, OUTER) and verified(args.server, INNER)):
        parser.error("expected the pinned Paper build 60 archive and expanded server")
    java = ["java", "-XX:-UsePerfData", "-Xmx256m"]
    with TemporaryDirectory() as temp, ZipFile(args.paperclip) as outer:
        work = Path(temp)
        libraries = [args.server]
        entries = set(outer.namelist())
        for row in outer.read("META-INF/libraries.list").decode().splitlines():
            digest, _, name = row.split("\t")
            name = "META-INF/libraries/" + name
            if name in entries:
                payload = outer.read(name)
                if sha256(payload).hexdigest() != digest:
                    raise ValueError("Paper embedded library digest mismatch")
                library = work / f"dep{len(libraries)}.jar"
                library.write_bytes(payload)
                libraries.append(library)
        main = ROOT / "src" / "main"
        classes = work / "classes"
        compiler = [*java, "-m", "jdk.compiler/com.sun.tools.javac.Main",
                    "-source", "21", "-target", "21", "-proc:none"]
        run([*compiler, "-classpath", pathsep.join(map(str, libraries)), "-d", str(classes),
             *map(str, sorted((main / "java").rglob("*.java")))], check=True)
        if args.verify:
            test = ROOT / "src" / "test" / "java" / "relay" / "container" / "ReceiptTest.java"
            tests = work / "tests"
            run([*compiler, "-classpath", str(classes), "-d", str(tests), str(test)], check=True)
            run([*java, "-ea", "-cp", f"{tests}{pathsep}{classes}", "relay.container.ReceiptTest"], check=True)
        with ZipFile(args.output, "x", compression=ZIP_DEFLATED) as output:
            for path in sorted(classes.rglob("*.class")):
                output.write(path, path.relative_to(classes))
            output.write(main / "resources" / "plugin.yml", "plugin.yml")


if __name__ == "__main__":
    main()
