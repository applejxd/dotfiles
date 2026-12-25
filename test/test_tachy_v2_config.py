"""tachy v2 の 2 層設定ローダ（tachy/config.py）の単体試験。全 OS 共通（非 Windows でも skip しない）。

優先順（repo 内 `.github/tachy.toml` ＞ ローカル `repos.toml` ＞ 機プロファイル既定）、ティア別の既定値導出、
すべての異常系が `FlowError` で止まること（fail-closed）を確かめる。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "home" / "dot_agents" / "skills" / "ai-pr-pipeline" / "scripts"))
from tachy import config as tc  # noqa: E402
from tachy.common import FlowError  # noqa: E402

SLUGS = ("gitea.test/owner/repo", "owner/repo")


@pytest.fixture
def home(tmp_path: Path) -> Path:
    h = tmp_path / "home"
    (h / ".config" / "tachy").mkdir(parents=True)
    return h


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    (r / ".github").mkdir(parents=True)
    return r


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def load(repo_root, home, env=None, slugs=SLUGS):
    return tc.load_config(repo_root, slugs, env=env or {}, home=home)


def repos_toml(home: Path) -> Path:
    return home / ".config" / "tachy" / "repos.toml"


# --- 優先順 -----------------------------------------------------------------------------------------------------------

def test_default_layer_is_fast_without_any_file(repo, home):
    cfg = load(repo, home)
    assert (cfg.tier, cfg.auto_merge, cfg.gate, cfg.auth_mode) == ("fast", True, "none", "user")
    assert cfg.source == "default"
    assert cfg.base_branch is None and cfg.require_peer_review is False
    assert cfg.app_config is None and cfg.app_pem is None and cfg.token_path is None


def test_machine_default_env_beats_config_toml_beats_fast(repo, home):
    write(home / ".config" / "tachy" / "config.toml", 'default_tier = "checked"\n')
    cfg = load(repo, home)
    assert cfg.tier == "checked" and cfg.source == "default"
    assert cfg.source_path and cfg.source_path.endswith("config.toml")
    cfg = load(repo, home, {"TACHY_DEFAULT_TIER": "strict"})
    assert cfg.tier == "strict" and cfg.source_path == "env:TACHY_DEFAULT_TIER"
    for blank in ("", "   ", "\t"):  # 設定されているなら、空・空白だけでも未指定扱いにしない（曖昧さを fail-closed にする）
        with pytest.raises(FlowError, match="TACHY_DEFAULT_TIER"):
            load(repo, home, {"TACHY_DEFAULT_TIER": blank})


def test_machine_checked_default_turns_auto_merge_off(repo, home):
    cfg = load(repo, home, {"TACHY_DEFAULT_TIER": "checked"})
    assert (cfg.tier, cfg.auto_merge, cfg.gate) == ("checked", False, "three-color")


def test_repo_file_beats_local_beats_default(repo, home):
    write(repos_toml(home), '[repos."owner/repo"]\ntier = "checked"\n')
    assert load(repo, home).source == "local"
    write(repo / ".github" / "tachy.toml", 'tier = "strict"\n')
    cfg = load(repo, home)
    assert (cfg.tier, cfg.source) == ("strict", "repo")
    assert cfg.source_path and cfg.source_path.endswith("tachy.toml")


def test_layers_are_not_merged(repo, home):
    """repo 内設定が見つかったら、ローカル設定の値（base_branch など）は混ぜない。"""
    write(repos_toml(home), '[repos."owner/repo"]\ntier = "checked"\nbase_branch = "develop"\n')
    write(repo / ".github" / "tachy.toml", 'tier = "fast"\n')
    cfg = load(repo, home)
    assert cfg.tier == "fast" and cfg.base_branch is None


def test_local_host_qualified_key_beats_short_key_and_matches_case_insensitively(repo, home):
    write(repos_toml(home), '[repos."owner/repo"]\ntier = "fast"\n[repos."Gitea.Test/Owner/Repo"]\ntier = "checked"\n')
    assert load(repo, home).tier == "checked"
    write(repos_toml(home), '[repos."OWNER/REPO"]\ntier = "strict"\n')
    assert load(repo, home).tier == "strict"


def test_local_entry_for_other_repo_does_not_apply(repo, home):
    write(repos_toml(home), '[repos."owner/other"]\ntier = "strict"\n')
    assert load(repo, home).source == "default"


def test_env_overrides_repos_toml_location(repo, home, tmp_path):
    custom = write(tmp_path / "custom.toml", '[repos."owner/repo"]\ntier = "checked"\nbase_branch = "develop"\n')
    cfg = load(repo, home, {"TACHY_REPOS_CONFIG": str(custom)})
    assert cfg.source == "local" and cfg.base_branch == "develop"
    assert cfg.source_path and cfg.source_path.startswith(str(custom))


def test_repo_root_none_skips_repo_layer(home):
    write(repos_toml(home), '[repos."owner/repo"]\ntier = "checked"\n')
    assert load(None, home).source == "local"


# --- CI 方針 ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("policy", [None, "auto", "required", "disabled"])
@pytest.mark.parametrize("layer", ["repo", "local"])
def test_ci_policy_from_repo_or_local(repo, home, policy, layer):
    setting = 'tier = "checked"\nauto_merge = false\n'
    if policy is not None:
        setting += f'ci_policy = "{policy}"\n'
    if layer == "repo":
        write(repo / tc.REPO_CONFIG_REL, setting)
    else:
        write(repos_toml(home), '[repos."owner/repo"]\n' + setting)
    cfg = load(repo, home)
    assert cfg.source == layer and cfg.ci_policy == (policy or "auto")


@pytest.mark.parametrize("literal", ['""', '"off"', "false", "1", '["auto"]'])
def test_ci_policy_rejects_unknown_or_non_string_values(literal):
    with pytest.raises(FlowError, match="ci_policy"):
        tc.config_from_text(f'tier = "checked"\nci_policy = {literal}\n', where="test", machine_tier="checked")


@pytest.mark.parametrize("tier", ["fast", "checked", "strict"])
@pytest.mark.parametrize("auto_merge", [True, False])
@pytest.mark.parametrize("policy", ["auto", "required", "disabled"])
def test_ci_policy_matrix(tier, auto_merge, policy):
    body = f'tier = "{tier}"\nauto_merge = {str(auto_merge).lower()}\nci_policy = "{policy}"\n'
    if policy == "disabled" and (tier, auto_merge) != ("checked", False):
        with pytest.raises(FlowError, match="ci_policy"):
            tc.config_from_text(body, where="test", machine_tier=tier)
    else:
        assert tc.config_from_text(body, where="test", machine_tier=tier).ci_policy == policy


def test_ci_policy_disabled_uses_resolved_auto_merge_default():
    body = 'tier = "checked"\nci_policy = "disabled"\n'
    assert tc.config_from_text(body, where="test", machine_tier="checked").ci_policy == "disabled"
    with pytest.raises(FlowError, match="auto_merge = false"):
        tc.config_from_text(body, where="test", machine_tier="fast")


# --- ティア別の既定値導出 ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ('tier = "fast"', ("fast", True, "none", "user")),
        ('tier = "checked"', ("checked", True, "three-color", "user")),
        ('tier = "checked"\nrequire_peer_review = true', ("checked", False, "three-color", "user")),
        ('tier = "checked"\nauto_merge = false', ("checked", False, "three-color", "user")),
        ('tier = "checked"\nrequire_peer_review = true\nauto_merge = true', ("checked", True, "three-color", "user")),
        ('tier = "strict"', ("strict", True, "codeowners", "github-app")),
        ('tier = "fast"\ngate = "three-color"\nauto_merge = false', ("fast", False, "three-color", "user")),
        ('tier = "fast"\nauth_mode = "github-app"', ("fast", True, "none", "github-app")),
    ],
)
def test_tier_derived_defaults(repo, home, body, expected):
    write(repo / ".github" / "tachy.toml", body + "\n")
    cfg = load(repo, home)
    assert (cfg.tier, cfg.auto_merge, cfg.gate, cfg.auth_mode) == expected


def test_all_keys_round_trip(repo, home):
    write(repo / ".github" / "tachy.toml", (
        'tier = "strict"\nbase_branch = "release/1.0"\nbranch_prefix = "ai/"\nauto_merge = false\n'
        'gate = "codeowners"\nauth_mode = "github-app"\napp_profile = "dotfiles-ai"\n'))
    cfg = load(repo, home)
    assert cfg.base_branch == "release/1.0" and cfg.auto_merge is False
    assert (cfg.branch_prefix, cfg.app_profile) == ("ai/", "dotfiles-ai")
    assert (cfg.app_config, cfg.app_pem, cfg.token_path) == (None, None, None)
    # token_path・app_config・app_pem はローカル設定だけに書ける（repo 内設定は作業ブランチで書き換えられるため）
    write(repos_toml(home), '[repos."owner/repo"]\ntier = "fast"\ntoken_path = "~/tok"\napp_config = "~/app.json"\napp_pem = "~/app.pem"\n')
    (repo / ".github" / "tachy.toml").unlink()
    cfg = load(repo, home)
    assert (cfg.app_config, cfg.app_pem, cfg.token_path) == ("~/app.json", "~/app.pem", "~/tok")


def test_checked_on_checked_machine_with_peer_review_false_explicit_auto_merge_true(repo, home):
    write(repo / ".github" / "tachy.toml", 'tier = "checked"\nauto_merge = true\n')
    assert load(repo, home, {"TACHY_DEFAULT_TIER": "checked"}).auto_merge is True


def test_checked_repo_on_personal_machine_auto_merges_but_company_machine_does_not(repo, home):
    write(repo / ".github" / "tachy.toml", 'tier = "checked"\n')
    assert load(repo, home).auto_merge is True
    assert load(repo, home, {"TACHY_DEFAULT_TIER": "checked"}).auto_merge is False


# --- 異常系（fail-closed） --------------------------------------------------------------------------------------------

BAD_ENTRIES = [
    ('tier = "fast"\nunknown_key = 1', "未知のキー"),
    ('tier = "fast"\nauto-merge = true', "未知のキー"),
    ("auto_merge = true", "tier が未指定"),
    ('tier = "turbo"', "tier"),
    ("tier = 1", "tier"),
    ('tier = ""', "tier"),
    ('tier = "fast"\nauto_merge = "yes"', "auto_merge"),
    ('tier = "fast"\nauto_merge = 1', "auto_merge"),
    ('tier = "fast"\nrequire_peer_review = "true"', "require_peer_review"),
    ('tier = "fast"\ngate = "red-light"', "gate"),
    ('tier = "fast"\ngate = true', "gate"),
    ('tier = "fast"\nauth_mode = "oauth"', "auth_mode"),
    ('tier = "fast"\nbase_branch = ""', "base_branch"),
    ('tier = "fast"\nbase_branch = "   "', "base_branch"),
    ('tier = "fast"\nbase_branch = 3', "base_branch"),
    ('tier = "fast"\nbase_branch = "a..b"', "不正なブランチ名"),
    ('tier = "fast"\nbase_branch = "-main"', "不正なブランチ名"),
    ('tier = "fast"\nbase_branch = "--upload-pack=x"', "不正なブランチ名"),
    ('tier = "fast"\nbase_branch = "a b"', "不正なブランチ名"),
    ('tier = "fast"\nbase_branch = "/main"', "不正なブランチ名"),
    ('tier = "fast"\nbase_branch = "main/"', "不正なブランチ名"),
    ('tier = "fast"\nbase_branch = "a//b"', "不正なブランチ名"),
    ('tier = "fast"\nbase_branch = "x.lock"', "不正なブランチ名"),
    ('tier = "fast"\nbase_branch = "a@{b"', "不正なブランチ名"),
    ('tier = "fast"\napp_pem = ""', "app_pem"),
    ('tier = "fast"\napp_config = "  "', "app_config"),
    ('tier = "fast"\ntoken_path = 5', "token_path"),
    ('tier = "fast"\n[nested]\nx = 1', "未知のキー"),
    ('tier = "fast"\napp_pem = "../secret.pem"', "`..`"),
    ('tier = "fast"\napp_config = "a/../../b"', "`..`"),
    ('tier = "fast"\napp_config = "a\\\\..\\\\b"', "`..`"),
    ('tier = "strict"\nauth_mode = "user"', "strict ティア"),
    ('tier = "strict"\ngate = "none"', "strict ティア"),
    ('tier = "strict"\nauth_mode = "user"\ngate = "none"', "strict ティア"),
    ('tier = "checked"\ngate = "none"', "checked ティア"),
    ('tier = "checked"\ngate = "codeowners"', "checked ティア"),
]


@pytest.mark.parametrize(("body", "needle"), BAD_ENTRIES)
def test_invalid_repo_file_fails_closed(repo, home, body, needle):
    write(repo / ".github" / "tachy.toml", body + "\n")
    with pytest.raises(FlowError, match=needle):
        load(repo, home)


REPO_ONLY_BAD_ENTRIES = [('tier = "fast"\ntoken_path = "~/tok"', "token_path は repo 内設定に書けません")]


@pytest.mark.parametrize(("body", "needle"), REPO_ONLY_BAD_ENTRIES)
def test_secret_location_cannot_come_from_repo_file(repo, home, body, needle):
    write(repo / ".github" / "tachy.toml", body + "\n")
    with pytest.raises(FlowError, match=needle):
        load(repo, home)


LOCAL_BAD_ENTRIES = [e for e in BAD_ENTRIES if "[nested]" not in e[0]]  # 表の入れ子は repo 内設定の試験だけで見る


@pytest.mark.parametrize(("body", "needle"), LOCAL_BAD_ENTRIES)
def test_invalid_local_entry_fails_closed(repo, home, body, needle):
    write(repos_toml(home), f'[repos."owner/repo"]\n{body}\n')
    with pytest.raises(FlowError, match=needle):
        load(repo, home)


def test_broken_toml_fails_closed_in_every_layer(repo, home):
    write(repo / ".github" / "tachy.toml", 'tier = "fast\n')
    with pytest.raises(FlowError, match="TOML が壊れています"):
        load(repo, home)
    (repo / ".github" / "tachy.toml").unlink()
    write(repos_toml(home), "[repos.\n")
    with pytest.raises(FlowError, match="TOML が壊れています"):
        load(repo, home)
    repos_toml(home).unlink()
    write(home / ".config" / "tachy" / "config.toml", "default_tier = \n")
    with pytest.raises(FlowError, match="TOML が壊れています"):
        load(repo, home)


def test_unreadable_toml_bytes_fail_closed(repo, home):
    (repo / ".github" / "tachy.toml").write_bytes(b"\xff\xfe\x00tier")
    with pytest.raises(FlowError):
        load(repo, home)


@pytest.mark.parametrize(
    "text",
    ['unexpected = 1\n', 'repos = 3\n', '[repos]\n"owner/repo" = "fast"\n', '[repos."owner/repo"]\ntier = "fast"\n\n[other]\nx = 1\n'],
)
def test_invalid_repos_toml_structure_fails_closed(repo, home, text):
    write(repos_toml(home), text)
    with pytest.raises(FlowError):
        load(repo, home)


def test_invalid_machine_settings_fail_closed(repo, home):
    write(home / ".config" / "tachy" / "config.toml", 'default_tier = "ultra"\n')
    with pytest.raises(FlowError, match="default_tier"):
        load(repo, home)
    write(home / ".config" / "tachy" / "config.toml", 'default_tier = "fast"\nextra = 1\n')
    with pytest.raises(FlowError, match="未知のキー"):
        load(repo, home)
    with pytest.raises(FlowError, match="TACHY_DEFAULT_TIER"):
        load(repo, home, {"TACHY_DEFAULT_TIER": "ultra"})


def test_explicit_paths_that_do_not_exist_fail_closed(repo, home, tmp_path):
    with pytest.raises(FlowError, match="TACHY_REPOS_CONFIG"):
        load(repo, home, {"TACHY_REPOS_CONFIG": str(tmp_path / "missing.toml")})
    with pytest.raises(FlowError, match="TACHY_CONFIG"):
        load(repo, home, {"TACHY_CONFIG": str(tmp_path / "missing.toml")})


def test_repos_toml_validates_only_the_matched_entry(repo, home):
    """他の repo のエントリの書き間違いで、無関係な repo を止めない（照合した 1 件だけを検証する）。"""
    write(repos_toml(home), '[repos."owner/other"]\ntier = "nope"\n[repos."owner/repo"]\ntier = "checked"\n')
    assert load(repo, home).tier == "checked"


def test_repo_file_layer_wins_before_a_broken_local_file_is_read(repo, home):
    """壊れた repos.toml は repo 内設定が無いときだけ読む（repo 内設定が優先され、見つかれば他の層は読まない）。"""
    write(repos_toml(home), "[repos.\n")
    write(repo / ".github" / "tachy.toml", 'tier = "fast"\n')
    assert load(repo, home).source == "repo"


def test_valid_branch_name_rules():
    from tachy.common import valid_branch_name

    for ok in ("main", "ai/x-1", "release/1.2.3", "feature_x"):
        assert valid_branch_name(ok), ok
    for ng in ("", "-x", "a..b", "a b", "a//b", "/a", "a/", "a.lock", "a/.hidden", "a@{1}", "a\nb", "a~1", "a:b", "x" * 201, None, 3):
        assert not valid_branch_name(ng), ng


def test_tier_invariants_accept_only_non_downgrading_combinations(repo, home):
    ok = [
        ('tier = "strict"\ngate = "codeowners"\nauth_mode = "github-app"', "strict"),
        ('tier = "checked"\ngate = "three-color"', "checked"),
        ('tier = "fast"\ngate = "none"', "fast"),
        ('tier = "fast"\ngate = "codeowners"', "fast"),
    ]
    for body, tier in ok:
        write(repo / ".github" / "tachy.toml", body + "\n")
        assert load(repo, home).tier == tier
    write(repos_toml(home), '[repos."owner/repo"]\ntier = "strict"\nauth_mode = "user"\n')
    (repo / ".github" / "tachy.toml").unlink()
    with pytest.raises(FlowError, match="strict ティア"):
        load(repo, home)


@pytest.mark.parametrize("body", [
    'tier = "strict"\ngate = "three-color"', 'tier = "strict"\ngate = "none"',
    'tier = "strict"\ngate = "three-color"\nauth_mode = "github-app"'])
def test_strict_accepts_only_the_codeowners_gate(repo, home, body):
    """strict + three-color は CODEOWNERS 検問・branch_prefix を素通りするため、設定解決時に fail-closed で拒否する。"""
    write(repo / ".github" / "tachy.toml", body + "\n")
    with pytest.raises(FlowError, match=r"gate = \"codeowners\""):
        load(repo, home)


def test_duplicate_repos_keys_that_collide_after_casefold_are_rejected(repo, home):
    write(repos_toml(home), '[repos."Owner/Repo"]\ntier = "fast"\n[repos."owner/repo"]\ntier = "strict"\n')
    with pytest.raises(FlowError, match="大文字小文字を除くと同じ"):
        load(repo, home)
    # 照合しない repo の組でも、曖昧なキーのまま黙って先勝ちにしない
    with pytest.raises(FlowError, match="大文字小文字を除くと同じ"):
        load(repo, home, slugs=("other/x",))


def test_non_regular_config_files_are_not_treated_as_absent(repo, home, tmp_path):
    machine = home / ".config" / "tachy" / "config.toml"
    machine.mkdir()
    with pytest.raises(FlowError, match="通常のファイルではありません"):
        load(repo, home)
    machine.rmdir()
    repos_toml(home).mkdir()
    with pytest.raises(FlowError, match="通常のファイルではありません"):
        load(repo, home)
    repos_toml(home).rmdir()
    try:
        repos_toml(home).symlink_to(tmp_path / "missing-target.toml")
    except (OSError, NotImplementedError):
        return
    with pytest.raises(FlowError, match="通常のファイルではありません"):
        load(repo, home)
    repos_toml(home).unlink()
    try:
        machine.symlink_to(tmp_path / "missing-target.toml")
    except (OSError, NotImplementedError):
        return
    with pytest.raises(FlowError, match="通常のファイルではありません"):
        load(repo, home)


def test_symlinked_repo_config_is_not_followed(repo, home, tmp_path):
    outside = write(tmp_path / "outside.toml", 'tier = "fast"\n')
    try:
        (repo / ".github" / "tachy.toml").symlink_to(outside)
    except (OSError, NotImplementedError):
        return
    with pytest.raises(FlowError, match="symlink"):
        load(repo, home)


def test_config_from_text_validates_like_a_file(home):
    cfg = tc.config_from_text('tier = "checked"\nrequire_peer_review = true\n', where="base", machine_tier="fast")
    assert (cfg.tier, cfg.auto_merge, cfg.require_peer_review) == ("checked", False, True)
    for bad in ('tier = "fast"\nx = 1', 'tier = "strict"\nauth_mode = "user"', 'tier = "fast"\ntoken_path = "~/t"', "tier ="):
        with pytest.raises(FlowError):
            tc.config_from_text(bad, where="base", machine_tier="fast")
