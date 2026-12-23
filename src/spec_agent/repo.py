"""Récupération du repo (zip), extraction sûre et exploration en lecture seule."""

from __future__ import annotations

import fnmatch
import re
import shutil
import stat
import threading
import zipfile
from collections import Counter
from pathlib import Path, PurePosixPath

import httpx

IGNORED_DIRS = {
    ".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", "target",
    ".next", ".idea", ".vscode", "vendor", ".tox", ".mypy_cache", ".pytest_cache", "coverage",
}
MAX_ZIP_BYTES = 500 * 1024 * 1024
MAX_EXTRACTED_BYTES = 1024 * 1024 * 1024
MAX_FILES = 50_000
MAX_TEXT_FILE_BYTES = 1024 * 1024
MAX_READ_LINES = 400
MAX_LINE_CHARS = 400

_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+$")
_extract_lock = threading.Lock()


class RepoError(Exception):
    pass


def normalize_repo(repo: str) -> str:
    """Accepte `owner/name` ou une URL GitHub et renvoie `owner/name`."""
    value = repo.strip()
    value = re.sub(r"^(https?://)?(www\.)?github\.com/", "", value)
    value = re.sub(r"\.git$", "", value).strip("/")
    value = "/".join(value.split("/")[:2])
    if not _REPO_RE.match(value):
        raise RepoError(f"Repo GitHub invalide : {repo!r} (attendu : owner/name)")
    return value


def _github_headers(token: str) -> dict[str, str]:
    headers = {"User-Agent": "spec-agent", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def download_github_zip(repo: str, ref: str, token: str, dest: Path) -> dict[str, str]:
    """Télécharge l'archive zip du repo à une ref donnée. Renvoie repo, ref et sha du commit."""
    repo = normalize_repo(repo)
    headers = _github_headers(token)
    with httpx.Client(timeout=120, follow_redirects=True, headers=headers) as client:
        if not ref:
            resp = client.get(f"https://api.github.com/repos/{repo}")
            _raise_for_github(resp, repo)
            ref = resp.json()["default_branch"]
        resp = client.get(
            f"https://api.github.com/repos/{repo}/commits/{ref}",
            headers={"Accept": "application/vnd.github.sha"},
        )
        _raise_for_github(resp, repo)
        sha = resp.text.strip()

        dest.parent.mkdir(parents=True, exist_ok=True)
        size = 0
        with client.stream("GET", f"https://api.github.com/repos/{repo}/zipball/{sha}") as stream:
            _raise_for_github(stream, repo)
            with dest.open("wb") as out:
                for chunk in stream.iter_bytes(1024 * 256):
                    size += len(chunk)
                    if size > MAX_ZIP_BYTES:
                        raise RepoError(f"Archive trop volumineuse (> {MAX_ZIP_BYTES // 2**20} Mo)")
                    out.write(chunk)
    return {"repo": repo, "ref": ref, "commit_sha": sha}


def _raise_for_github(resp: httpx.Response, repo: str) -> None:
    if resp.status_code in (401, 403, 404):
        raise RepoError(
            f"GitHub a répondu {resp.status_code} pour {repo}. Repo introuvable, "
            "ou privé sans GITHUB_TOKEN valide, ou quota d'API dépassé."
        )
    resp.raise_for_status()


def extract_zip(zip_path: Path, dest: Path) -> Path:
    """Extrait le zip dans `dest` sans suivre les liens ni sortir du dossier.

    Si l'archive a un unique dossier racine (cas des zipball GitHub), il est retiré.
    L'extraction est idempotente : un marqueur évite de refaire le travail quand
    plusieurs tâches du même worker demandent le même repo.
    """
    marker = dest.parent / f".{dest.name}.ready"  # hors du dépôt, invisible pour l'agent
    with _extract_lock:
        if marker.exists():
            return dest
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True)
        root = dest.resolve()
        with zipfile.ZipFile(zip_path) as archive:
            infos = [i for i in archive.infolist() if not i.is_dir()]
            if len(infos) > MAX_FILES:
                raise RepoError(f"Trop de fichiers dans l'archive ({len(infos)})")
            tops = {PurePosixPath(i.filename).parts[0] for i in infos if i.filename}
            nested = all(len(PurePosixPath(i.filename).parts) > 1 for i in infos)
            strip = 1 if len(tops) == 1 and nested else 0
            total = 0
            for info in infos:
                mode = info.external_attr >> 16
                if stat.S_ISLNK(mode):
                    continue  # jamais de lien symbolique
                parts = PurePosixPath(info.filename).parts[strip:]
                if not parts or any(p in ("..", "") for p in parts):
                    continue
                target = (root / Path(*parts)).resolve()
                if not target.is_relative_to(root):
                    continue
                total += info.file_size
                if total > MAX_EXTRACTED_BYTES:
                    raise RepoError("Archive trop volumineuse une fois décompressée")
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as src, target.open("wb") as out:
                    shutil.copyfileobj(src, out)
        marker.write_text("ok")
        return dest


# Fichiers de configuration donnés d'office aux agents quand le dépôt est lu par sa carte.
PROJECT_FILES = frozenset(
    {
        "pyproject.toml", "setup.cfg", "setup.py", "requirements.txt", "tox.ini", "noxfile.py", "package.json",
        "tsconfig.json", "go.mod", "Cargo.toml", "pom.xml", "build.gradle", "build.gradle.kts", "Gemfile",
        "composer.json", "Makefile", "Dockerfile", "docker-compose.yml", "docker-compose.yaml", "compose.yaml",
        ".pre-commit-config.yaml", ".gitlab-ci.yml",
    }
)  # fmt: skip
PROJECT_GLOBS = (".github/workflows/*.yml", ".github/workflows/*.yaml")


class RepoExplorer:
    """Exploration en lecture seule d'un repo extrait. Aucun code du repo n'est exécuté."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    # -- chemins -------------------------------------------------------------
    def resolve(self, rel: str) -> Path:
        rel = (rel or ".").strip().lstrip("/")
        path = (self.root / rel).resolve()
        if not path.is_relative_to(self.root):
            raise RepoError(f"Chemin hors du repo : {rel}")
        return path

    def rel(self, path: Path) -> str:
        return path.resolve().relative_to(self.root).as_posix()

    def iter_files(self, base: Path | None = None):
        base = base or self.root
        stack = [base]
        while stack:
            current = stack.pop()
            try:
                entries = sorted(current.iterdir(), key=lambda p: p.name)
            except OSError:
                continue
            for entry in entries:
                if entry.is_symlink() or entry.name == ".spec-agent-ready":
                    continue
                if entry.is_dir():
                    if entry.name not in IGNORED_DIRS:
                        stack.append(entry)
                elif entry.is_file():
                    yield entry

    @staticmethod
    def is_text(path: Path) -> bool:
        try:
            if path.stat().st_size > MAX_TEXT_FILE_BYTES:
                return False
            with path.open("rb") as handle:
                return b"\0" not in handle.read(4096)
        except OSError:
            return False

    def line_count(self, rel: str) -> int | None:
        try:
            path = self.resolve(rel)
        except RepoError:
            return None
        if not path.is_file():
            return None
        if not self.is_text(path):
            return 0
        with path.open("rb") as handle:
            return sum(1 for _ in handle)

    # -- outils exposés à l'agent -------------------------------------------
    def list_dir(self, path: str = ".", depth: int = 2) -> str:
        base = self.resolve(path)
        if not base.is_dir():
            return f"Erreur : {path} n'est pas un dossier."
        depth = max(1, min(int(depth), 4))
        lines: list[str] = []

        def walk(directory: Path, level: int) -> None:
            try:
                entries = sorted(directory.iterdir(), key=lambda p: (p.is_file(), p.name))
            except OSError:
                return
            for entry in entries:
                if entry.is_symlink() or entry.name == ".spec-agent-ready":
                    continue
                if len(lines) >= 400:
                    return
                indent = "  " * level
                if entry.is_dir():
                    if entry.name in IGNORED_DIRS:
                        continue
                    lines.append(f"{indent}{entry.name}/")
                    if level + 1 < depth:
                        walk(entry, level + 1)
                else:
                    lines.append(f"{indent}{entry.name} ({entry.stat().st_size} o)")

        walk(base, 0)
        if len(lines) >= 400:
            lines.append("… (liste tronquée, ciblez un sous-dossier)")
        return "\n".join(lines) or "(dossier vide)"

    def read_file(self, path: str, start_line: int = 1, end_line: int | None = None) -> str:
        target = self.resolve(path)
        if not target.is_file():
            return f"Erreur : fichier introuvable : {path}"
        if not self.is_text(target):
            return f"Erreur : {path} est binaire ou trop volumineux pour être lu."
        text = target.read_text(encoding="utf-8", errors="replace").splitlines()
        total = len(text)
        start = max(1, int(start_line))
        end = total if end_line is None else min(int(end_line), total)
        end = min(end, start + MAX_READ_LINES - 1)
        rows = [f"{n:>5}| {text[n - 1][:MAX_LINE_CHARS]}" for n in range(start, end + 1)]
        header = f"# {self.rel(target)} — lignes {start}-{end} sur {total}"
        if end < total:
            header += f" (suite : start_line={end + 1})"
        return header + "\n" + "\n".join(rows)

    def project_files(self, max_chars: int = 48_000, max_lines: int = 250) -> str:
        """Fichiers de configuration du projet, numérotés comme le fait `read_file`.

        Presque toutes les sections les consultent (dépendances, outils, intégration continue) :
        les donner une fois dans le contexte commun évite que chacune les relise.
        """
        chosen = []
        for file in self.iter_files():
            rel = self.rel(file)
            if (rel in PROJECT_FILES or any(fnmatch.fnmatch(rel, glob) for glob in PROJECT_GLOBS)) and self.is_text(file):
                chosen.append(rel)
        parts: list[str] = []
        used = 0
        for rel in sorted(chosen, key=lambda r: (r.count("/"), r)):
            text = self.read_file(rel, 1, max_lines)
            if used + len(text) > max_chars:
                continue
            parts.append(text)
            used += len(text)
        return "\n\n".join(parts)

    def find_files(self, glob: str, max_results: int = 200) -> str:
        matches = []
        for file in self.iter_files():
            rel = self.rel(file)
            if fnmatch.fnmatch(rel, glob) or fnmatch.fnmatch(file.name, glob):
                matches.append(rel)
                if len(matches) >= max_results:
                    matches.append("… (tronqué)")
                    break
        return "\n".join(matches) or "Aucun fichier ne correspond."

    def search_code(self, pattern: str, glob: str = "", max_results: int = 60) -> str:
        try:
            regex = re.compile(pattern, re.IGNORECASE)
        except re.error as exc:
            return f"Erreur : expression régulière invalide ({exc})."
        results: list[str] = []
        for file in self.iter_files():
            rel = self.rel(file)
            if glob and not (fnmatch.fnmatch(rel, glob) or fnmatch.fnmatch(file.name, glob)):
                continue
            if not self.is_text(file):
                continue
            try:
                with file.open(encoding="utf-8", errors="replace") as handle:
                    for number, line in enumerate(handle, 1):
                        if regex.search(line):
                            results.append(f"{rel}:{number}: {line.strip()[:200]}")
                            if len(results) >= max_results:
                                results.append("… (tronqué, affinez la recherche)")
                                return "\n".join(results)
            except OSError:
                continue
        return "\n".join(results) or "Aucune correspondance."

    # -- vue d'ensemble donnée à chaque agent -------------------------------
    def overview(self) -> dict:
        extensions: Counter[str] = Counter()
        count = 0
        size = 0
        for file in self.iter_files():
            count += 1
            size += file.stat().st_size
            extensions[file.suffix.lower() or "(sans extension)"] += 1
        return {
            "file_count": count,
            "total_bytes": size,
            "top_extensions": extensions.most_common(12),
            "tree": self.list_dir(".", depth=2),
        }
