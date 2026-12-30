"""Create and remove the temporary clones used to review one pull request.

Every review gets clones of its own, so that a mutation left behind by one
reviewer cannot change what another reviewer, or a later review, sees.
"""

import argparse
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile

from pr_watch import (WatchError, pull_request_argument, read_json, run_command, run_gh,
                      write_json)

GIT_TIMEOUT_SECONDS = 300
WORKSPACE_PREFIX = "pr-review-"
# Written last and removed last, so an interrupted removal can be repeated.
RECORD_NAME = "review-workspace.json"
REVIEWERS = ("agent", "codex")


def run_git(arguments: list[str]) -> str:
    """Return the output of ``git``, raising WatchError when it fails."""
    try:
        completed = run_command(["git", *arguments], GIT_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as error:
        raise WatchError(f"git が {GIT_TIMEOUT_SECONDS} 秒以内に終わりませんでした") from error
    except OSError as error:
        raise WatchError(f"git を起動できませんでした（{type(error).__name__}）") from error
    if completed.returncode != 0:
        # git's own message may hold local paths, so it goes to stderr only.
        print(completed.stderr, file=sys.stderr, flush=True)
        raise WatchError(f"git が終了コード {completed.returncode} で失敗しました")
    return completed.stdout.strip()


def fetch_target(key: str) -> dict:
    """Return the head and base of an open pull request given as ``owner/name#number``."""
    repository, _, number = key.partition("#")
    response = run_gh(["api", f"repos/{repository}/pulls/{number}"])
    try:
        if response["state"] != "open":
            raise WatchError("PR が open ではありません")
        return {"pull_request": key, "head": response["head"]["sha"],
                "base_ref": response["base"]["ref"], "url": f"https://github.com/{repository}"}
    except (KeyError, TypeError) as error:
        raise WatchError("gh の出力を読み取れませんでした") from error


def clone_head(target: dict, destination: Path) -> tuple[str, str]:
    """Clone the repository at the pull request head and return the base head and merge base."""
    number = target["pull_request"].partition("#")[2]
    run_git(["clone", "--quiet", target["url"], str(destination)])
    in_clone = ["-C", str(destination)]
    run_git([*in_clone, "fetch", "--quiet", "origin", f"refs/pull/{number}/head"])
    if run_git([*in_clone, "rev-parse", "FETCH_HEAD"]) != target["head"]:
        raise WatchError("準備の途中で PR の head が変わりました。もう一度実行してください")
    run_git([*in_clone, "checkout", "--quiet", "--detach", target["head"]])
    base_head = run_git([*in_clone, "rev-parse", f"refs/remotes/origin/{target['base_ref']}"])
    return base_head, run_git([*in_clone, "merge-base", base_head, target["head"]])


def remove_tree(directory: Path) -> None:
    """Remove a directory, including the read-only files that Git creates.

    Only Windows refuses to remove a read-only file. Elsewhere the permissions of its
    directory decide, and changing those of a link would change the file it points to.
    """
    def make_writable_and_retry(function, path, error):
        """Retry a removal that Windows refused because the file is read-only."""
        if os.name != "nt" or not isinstance(error, PermissionError):
            raise error
        os.chmod(path, stat.S_IRWXU)
        function(path)

    shutil.rmtree(directory, onexc=make_writable_and_retry)


def directory_identity(directory: Path) -> str:
    """Return what tells a directory from another one that takes its path later."""
    # A string, because the number can exceed what other JSON readers keep exactly.
    return str(directory.stat().st_ino)


def create_workspace(key: str) -> dict:
    """Create a workspace with one clone per reviewer and return its record.

    A workspace that could not be completed is removed again.
    """
    target = fetch_target(key)
    workspace = Path(tempfile.mkdtemp(prefix=WORKSPACE_PREFIX)).resolve()
    try:
        # Not in threads: an interruption must stop git before the workspace is removed,
        # or git would create it again.
        bases = {clone_head(target, workspace / reviewer) for reviewer in REVIEWERS}
        if len(bases) != 1:
            raise WatchError("準備の途中でベースが変わりました。もう一度実行してください")
        base_head, merge_base = bases.pop()
        call_directory = Path(tempfile.mkdtemp(prefix="codex-invocation-", dir=workspace))
        record = {
            "workspace": workspace.as_posix(),
            "workspace_identity": directory_identity(workspace),
            "pull_request": key,
            "head": target["head"],
            "base_ref": target["base_ref"],
            "base_head": base_head,
            "merge_base": merge_base,
            **{reviewer: (workspace / reviewer).as_posix() for reviewer in REVIEWERS},
            "codex_call": call_directory.as_posix(),
        }
        write_json(workspace / RECORD_NAME, record)
    except BaseException:
        remove_tree(workspace)
        raise
    return record


def remove_workspace(workspace: Path) -> None:
    """Remove a workspace made by ``create_workspace``, refusing any other directory."""
    resolved = workspace.resolve()
    # Compared with the path as given, so a link to a workspace is refused as well.
    if (not workspace.is_absolute() or workspace != resolved
            or resolved.parent != Path(tempfile.gettempdir()).resolve()
            or not resolved.name.startswith(WORKSPACE_PREFIX)):
        raise WatchError("作成時に出力された workspace のパスを、そのまま指定してください")
    record_path = resolved / RECORD_NAME
    try:
        record = read_json(record_path, {})
    except ValueError:
        record = {}
    if (not isinstance(record, dict) or record.get("workspace") != resolved.as_posix()
            or record.get("workspace_identity") != directory_identity(resolved)):
        raise WatchError("このスクリプトが作った記録がないので、削除しません")
    for entry in resolved.iterdir():
        if entry == record_path:
            continue
        if entry.is_dir() and not entry.is_symlink() and not entry.is_junction():
            remove_tree(entry)
        else:
            entry.unlink()
    record_path.unlink()
    try:
        resolved.rmdir()
    except OSError:
        # Windows refuses this while a program has it as its current directory.
        write_json(record_path, record)
        raise


def build_parser() -> argparse.ArgumentParser:
    """Return the command line parser."""
    parser = argparse.ArgumentParser(description="PR のレビューに使う一時的な clone を準備し、片付ける")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="clone を準備し、場所と SHA を JSON で出力する")
    create.add_argument("pull_request", type=pull_request_argument, metavar="OWNER/NAME#NUMBER")
    remove = commands.add_parser("remove", help="create で作ったディレクトリを削除する")
    remove.add_argument("workspace", type=Path, metavar="WORKSPACE", help="create が出力した workspace")
    return parser


def main(arguments: list[str] | None = None) -> int:
    """Run the selected command and return its exit code."""
    # Windows pipes default to a legacy code page that cannot carry every message.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    options = build_parser().parse_args(arguments)
    try:
        if options.command == "create":
            print(json.dumps(create_workspace(options.pull_request), ensure_ascii=False, indent=2))
        else:
            remove_workspace(options.workspace)
    except WatchError as error:
        print(f"エラー: {error}", file=sys.stderr)
        return 1
    except OSError as error:
        # The full message would repeat a local path, which may be pasted into a public report.
        print(f"エラー: ファイルを操作できませんでした（{error.strerror}）", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
