"""Each install's engineer works on its own alt-agi repository (ENGINEER_REPO)."""

import pytest

from alt_agi.engineer.config import DEFAULT_REPO, REPO, _repo


def test_the_default_and_a_fork_are_accepted():
    assert REPO == DEFAULT_REPO and _repo("someone/alt-agi") == "someone/alt-agi"


@pytest.mark.parametrize("bad", ["alt-agi", "a/b/c", "owner/", "https://github.com/x/y", "o w/n"])
def test_anything_but_owner_slash_name_is_refused(bad):
    with pytest.raises(ValueError, match="owner/name"):
        _repo(bad)
