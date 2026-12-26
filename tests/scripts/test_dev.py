import dev


def test_each_worktree_gets_its_own_ports() -> None:
    paths = [f"/repo/.claude/worktrees/{number}" for number in range(20)]
    ports = [dev.default_port(app, path, paths) for path in paths for app in dev.APPS]

    assert len(set(ports)) == len(ports)


def test_slots_do_not_collide_even_when_hashes_do() -> None:
    paths = ["/a", "/b", "/c"]

    assert sorted(dev.worktree_slot(path, paths, slots=3) for path in paths) == [0, 1, 2]


def test_port_is_stable_for_a_path() -> None:
    assert dev.default_port("vault", "/repo", ["/repo"]) == dev.default_port("vault", "/repo", [])
