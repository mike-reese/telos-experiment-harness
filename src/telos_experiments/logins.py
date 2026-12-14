"""The login files of this computer, and how the harness hands them to a container.

The harness knows the agent tools and where each keeps its login, the way it knows Docker. It
knows no system. The table is fixed: the owner uses no API key, and the locations never
differ, so nothing declares them. Before the start of each container of an experiment arm,
the runner copies each login that is present on this computer into the agent home the
contract fixes, `AGENT_HOME`, the same way for every image. The store records the names of
the logins handed, never their content. A conformance episode hands none.

| Login | On this computer | In the container |
| --- | --- | --- |
| `codex` | `~/.codex/auth.json` | `/home/agent/.codex/auth.json` |
| `claude` | `~/.claude/.credentials.json` | `/home/agent/.claude/.credentials.json` |

One file each. No other file of `~/.codex` or `~/.claude` is read: the session history stays
on this computer. A login absent on this computer is not handed and is not a refusal: the
harness does not know which provider an arm uses. A run that needed an absent login fails
inside the container, and the record shows which logins were handed.
"""

import shutil
from dataclasses import dataclass, replace
from pathlib import Path

from telos_contracts.judge import AGENT_HOME


@dataclass(frozen=True)
class Login:
    """One login of the table. In `LOGINS`, `file` is relative to a home directory; a login
    that `present` returns has `file` bound to the file on this computer."""

    name: str
    file: Path  # the login file: relative to a home in `LOGINS`; absolute after `present`
    directory: str  # the directory under the agent home that holds it

    @property
    def target(self) -> str:
        """The directory in the container the file goes into."""
        return f"{AGENT_HOME}/{self.directory}"

    def stage(self, tmp: Path) -> Path:
        """Copy the one file into `<tmp>/<directory>/` and return that directory.

        The directory is named as the target directory, so that one `docker cp` of its
        contents into the target creates the target directory under the agent home and
        copies the file. Nothing else of this computer's directory is staged.
        """
        directory = Path(tmp) / self.directory
        directory.mkdir()
        shutil.copy(self.file, directory / self.file.name)
        return directory


LOGINS = (
    Login("codex", Path(".codex/auth.json"), ".codex"),
    Login("claude", Path(".claude/.credentials.json"), ".claude"),
)


def present(home: Path) -> tuple[Login, ...]:
    """The logins of the table whose file exists under `home`, in table order, each bound to
    its file. The runner calls it with the home of the harness process."""
    home = Path(home)
    return tuple(
        replace(login, file=home / login.file)
        for login in LOGINS
        if (home / login.file).is_file()
    )
