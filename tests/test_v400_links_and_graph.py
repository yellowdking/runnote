"""Regression suite for RunNote v4.0.0 Bi-directional Wiki-Links, Backlinks, Node Mounts & Knowledge Graph."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import runnote
from runnote.api import LinksApiMixin, RunNoteApi
from runnote.domains.links_api import extract_diagram_nodes_map, extract_note_wikilinks, normalize_node_links
from runnote.vault import VaultManager
from runnote.vault_codec import html_to_markdown, markdown_to_html

FAST_KDF = {
    "algorithm": "argon2id",
    "memory_cost": 8192,
    "iterations": 1,
    "lanes": 1,
    "key_len": 32,
}

EXPECTED_IOS_VENDORED_SHA256 = {
    "web/styles/tokens.css": "A8A4D6080933824FF494207F6CA331D183ED68A27383B24D002E2B6A9474E900",
    "web/styles/editors.css": "4E3DD6353EA01DE4C30298F6724B7B5FEC8A857C28FF7390C6A43A1EEA036C5E",
    "web/js/icons.js": "1DAA08CD1665F23D9FB0790A0DD015B166D0A3CD89CC1D5026FEC4EBD649DB1B",
    "web/js/editors/sketch-editor.js": "650175874C9D33BB70B3618948DCCF58034E39E7FE4F9E531C29E0B528802BAA",
    "web/js/editors/mindmap-editor.js": "BC4A09B65DB153A33649C3C6DDBA37F8D3D69214CB73A9284C731D84811ED44B",
    "web/js/editors/topology-editor.js": "F3F5C5C6112EAFC2EDF1577F09EFEF1AD95735EF0E579ABA5AD9F8C1FDD8E7E9",
}


class V400LinksAndGraphTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self._tmp.name)
        self.vm = VaultManager(self.root / "RunNoteConfig", kdf_params=FAST_KDF)
        self.vm.init_vault("password", "LinksPass400")
        for s in list(self.vm.list_notes({"trashed": False})):
            self.vm.delete_note(s["id"], permanent=True)
        self.api = RunNoteApi(self.vm)

    def tearDown(self) -> None:
        self.api.shutdown()
        self._tmp.cleanup()

    def test_01_wikilink_html_markdown_roundtrip_and_relations_resolution(self) -> None:
        # 1. Markdown <-> HTML lossless round-trip for `[[标题]]`, `[[id|标题]]`, inline code guard & GFM tables
        src_md = (
            "# 架构索引\n\n"
            "请查阅 [[异地冷备策略]] 与 [[note-gw-01|核心网关排障]]，但忽略行内代码 `[[not_a_link]]`。\n\n"
            "```\n"
            "[[fenced_code_ignored]]\n"
            "```\n\n"
            "| 模块 | 关联文档 |\n"
            "| --- | --- |\n"
            "| 路由 | [[备份规范]] |"
        )
        rendered_html = markdown_to_html(src_md)
        self.assertIn(
            '<a class="rn-wikilink" data-note-id="" data-note-title="异地冷备策略">[[异地冷备策略]]</a>',
            rendered_html,
        )
        self.assertIn(
            '<a class="rn-wikilink" data-note-id="note-gw-01" data-note-title="核心网关排障">[[核心网关排障]]</a>',
            rendered_html,
        )
        self.assertIn("<code>[[not_a_link]]</code>", rendered_html)
        self.assertNotIn('data-note-title="not_a_link"', rendered_html)
        self.assertNotIn('data-note-title="fenced_code_ignored"', rendered_html)

        roundtrip_md = html_to_markdown(rendered_html)
        self.assertEqual(roundtrip_md, src_md)
        self.assertEqual(markdown_to_html(roundtrip_md), rendered_html)

        # 2. Outgoing & Backlinks resolution across HTML `data-note-id`, `[[noteId|...]]`, exact `[[title]]`, and Trash guard
        n_target_a = self.api.create_note({"type": "text", "title": "异地冷备策略"})["note"]
        n_target_b = self.api.create_note({"type": "text", "title": "核心网关排障"})["note"]
        n_diag = self.api.create_note({"type": "sketch", "title": "机柜草图"})["note"]

        n_hub = self.api.create_note(
            {
                "type": "text",
                "title": "运维总览",
                "content": {
                    "html": (
                        f"<p>先执行 "
                        f'<a class="rn-wikilink" data-note-id="" data-note-title="异地冷备策略">[[异地冷备策略]]</a>'
                        f"，再对照 "
                        f'<a class="rn-wikilink" data-note-id="{n_target_b["id"]}" data-note-title="旧标题别名">[[旧标题别名]]</a>'
                        f"</p>"
                        f"<pre><code>[[异地冷备策略]]</code></pre>"
                    ),
                    "markdown": f"先执行 [[异地冷备策略]]，再对照 [[{n_target_b['id']}|旧标题别名]]",
                    "embeds": [{"sourceNoteId": n_diag["id"], "type": "sketch", "title": "机柜草图"}],
                },
            }
        )["note"]

        n_trashed_linker = self.api.create_note(
            {
                "type": "text",
                "title": "已废弃引用",
                "content": {"html": "<p>[[异地冷备策略]]</p>", "markdown": "[[异地冷备策略]]", "embeds": []},
            }
        )["note"]
        self.api.delete_note(n_trashed_linker["id"], permanent=False)

        rel_hub = self.api.links_get_note_relations(n_hub["id"])
        self.assertTrue(rel_hub["ok"])
        out_ids = {x["noteId"] for x in rel_hub["outgoing"]}
        self.assertEqual(out_ids, {n_target_a["id"], n_target_b["id"], n_diag["id"]})

        rel_a = self.api.links_get_note_relations(n_target_a["id"])
        self.assertTrue(rel_a["ok"])
        self.assertEqual(len(rel_a["backlinks"]), 1)
        self.assertEqual(rel_a["backlinks"][0]["sourceNoteId"], n_hub["id"])
        self.assertEqual(rel_a["backlinks"][0]["sourceTitle"], "运维总览")
        self.assertEqual(rel_a["backlinks"][0]["kind"], "wikilink")
        self.assertIn("异地冷备策略", rel_a["backlinks"][0]["contextSnippet"])

        rel_b = self.api.links_get_note_relations(n_target_b["id"])
        self.assertEqual([x["sourceNoteId"] for x in rel_b["backlinks"]], [n_hub["id"]])

        rel_diag = self.api.links_get_note_relations(n_diag["id"])
        self.assertEqual(len(rel_diag["backlinks"]), 1)
        self.assertEqual(rel_diag["backlinks"][0]["kind"], "embed")

        extracted_refs = extract_note_wikilinks(self.vm.get_note(n_hub["id"]))
        self.assertEqual(len(extracted_refs), 2)

    def test_02_links_resolve_or_create_by_id_title_and_on_demand_creation(self) -> None:
        existing = self.api.create_note({"type": "text", "title": "OpenWrt 拨号配置"})["note"]

        # Resolve by exact ID
        r_id = self.api.links_resolve_or_create(existing["id"], create_if_missing=False)
        self.assertTrue(r_id["ok"])
        self.assertFalse(r_id["created"])
        self.assertEqual(r_id["note"]["id"], existing["id"])

        # Resolve by case-insensitive exact title & `[[id|title]]` syntax
        r_title = self.api.links_resolve_or_create("openwrt 拨号配置", create_if_missing=True)
        self.assertTrue(r_title["ok"])
        self.assertFalse(r_title["created"])
        self.assertEqual(r_title["note"]["id"], existing["id"])

        r_pipe = self.api.links_resolve_or_create(f"[[{existing['id']}|OpenWrt 拨号配置]]", create_if_missing=True)
        self.assertTrue(r_pipe["ok"])
        self.assertFalse(r_pipe["created"])
        self.assertEqual(r_pipe["note"]["id"], existing["id"])

        # Missing note with create_if_missing=False returns note=None
        r_miss = self.api.links_resolve_or_create("尚未创建的笔记", create_if_missing=False)
        self.assertTrue(r_miss["ok"])
        self.assertIsNone(r_miss["note"])
        self.assertFalse(r_miss["created"])

        # Missing note with create_if_missing=True creates a new text note on demand
        r_new = self.api.links_resolve_or_create("VLAN 划分细则", create_if_missing=True)
        self.assertTrue(r_new["ok"])
        self.assertTrue(r_new["created"])
        self.assertEqual(r_new["note"]["type"], "text")
        self.assertEqual(r_new["note"]["title"], "VLAN 划分细则")
        self.assertTrue(self.vm.has_note(r_new["note"]["id"]))

    def test_03_topology_and_mindmap_node_mounts_persist_and_surface_backlink_labels(self) -> None:
        topo_note = self.api.create_note(
            {
                "type": "topology",
                "title": "总部核心拓扑",
                "content": {
                    "gridSnap": True,
                    "viewport": {"x": 0, "y": 0, "zoom": 1},
                    "groups": [],
                    "nodes": [
                        {"id": "dev-gw", "deviceType": "router", "name": "核心网关", "ip": "10.0.0.1", "x": 100, "y": 100},
                        {"id": "dev-nas", "deviceType": "nas", "name": "冷备存储阵列", "ip": "10.0.10.20", "x": 320, "y": 100},
                    ],
                    "links": [],
                },
            }
        )["note"]

        mm_note = self.api.create_note(
            {
                "type": "mindmap",
                "title": "灾备演练导图",
                "content": {
                    "layout": "balanced",
                    "viewport": {"x": 0, "y": 0, "zoom": 1},
                    "rootId": "root",
                    "nodes": {
                        "root": {"id": "root", "parentId": None, "text": "年度灾备", "order": 0},
                        "b-drill": {"id": "b-drill", "parentId": "root", "text": "断电切换流程", "order": 0},
                    },
                },
            }
        )["note"]

        self.assertEqual(extract_diagram_nodes_map(topo_note)["dev-gw"], "核心网关")
        self.assertEqual(extract_diagram_nodes_map(mm_note)["b-drill"], "断电切换流程")

        gw_doc = self.api.create_note({"type": "text", "title": "防火墙 ACL 规则表"})["note"]

        # 1. Mount existing note onto Topology router node `"核心网关"`
        m1 = self.api.links_mount_node_note(topo_note["id"], "dev-gw", target_note_id=gw_doc["id"])
        self.assertTrue(m1["ok"])
        self.assertFalse(m1["created"])
        self.assertEqual(m1["nodeLinks"]["dev-gw"], [{"noteId": gw_doc["id"], "noteTitle": "防火墙 ACL 规则表"}])

        # Verify persisted on encrypted disk
        disk_topo = self.vm.get_note(topo_note["id"])
        self.assertEqual(
            normalize_node_links(disk_topo["content"].get("nodeLinks")),
            {"dev-gw": [{"noteId": gw_doc["id"], "noteTitle": "防火墙 ACL 规则表"}]},
        )

        # 2. Create-and-mount new note on the fly onto Mindmap branch `"b-drill"` AND also mount `gw_doc` on Mindmap
        m2 = self.api.links_mount_node_note(mm_note["id"], "b-drill", create_title="UPS 续航巡检记录")
        self.assertTrue(m2["ok"])
        self.assertTrue(m2["created"])
        ups_note_id = m2["targetNote"]["id"]
        self.assertEqual(m2["targetNote"]["title"], "UPS 续航巡检记录")
        self.api.links_mount_node_note(mm_note["id"], "b-drill", target_note_id=gw_doc["id"])

        # 3. Target note `gw_doc`'s backlinks explicitly show `"拓扑 · 核心网关"` and `"导图 · 断电切换流程"`!
        rel_gw = self.api.links_get_note_relations(gw_doc["id"])
        self.assertTrue(rel_gw["ok"])
        by_src = {b["sourceNoteId"]: b for b in rel_gw["backlinks"]}
        self.assertIn(topo_note["id"], by_src)
        self.assertIn(mm_note["id"], by_src)

        topo_bl = by_src[topo_note["id"]]
        self.assertEqual(topo_bl["kind"], "node_mount")
        self.assertEqual(topo_bl["viaNodeId"], "dev-gw")
        self.assertEqual(topo_bl["viaNodeLabel"], "核心网关")
        self.assertEqual(topo_bl["contextSnippet"], "拓扑 · 核心网关")

        mm_bl = by_src[mm_note["id"]]
        self.assertEqual(mm_bl["viaNodeId"], "b-drill")
        self.assertEqual(mm_bl["viaNodeLabel"], "断电切换流程")
        self.assertEqual(mm_bl["contextSnippet"], "导图 · 断电切换流程")

        # Self-mount rejected cleanly
        bad_self = self.api.links_mount_node_note(topo_note["id"], "dev-gw", target_note_id=topo_note["id"])
        self.assertFalse(bad_self["ok"])
        self.assertEqual(bad_self["code"], "INVALID_ARGUMENT")

        # 4. Unmounting removes target from `nodeLinks` and cleans up empty node key
        unm = self.api.links_unmount_node_note(topo_note["id"], "dev-gw", gw_doc["id"])
        self.assertTrue(unm["ok"])
        self.assertEqual(unm["nodeLinks"], {})
        rel_gw_after = self.api.links_get_note_relations(gw_doc["id"])
        self.assertEqual([b["sourceNoteId"] for b in rel_gw_after["backlinks"]], [mm_note["id"]])
        self.assertTrue(self.vm.has_note(ups_note_id))

    def test_04_links_get_graph_nodes_and_deduplicated_edges(self) -> None:
        n_doc1 = self.api.create_note({"type": "text", "title": "系统设计"})["note"]
        n_doc2 = self.api.create_note({"type": "text", "title": "接口契约"})["note"]
        n_sketch = self.api.create_note({"type": "sketch", "title": "线框草图"})["note"]
        n_topo = self.api.create_note(
            {
                "type": "topology",
                "title": "生产集群",
                "content": {
                    "nodes": [
                        {"id": "srv-1", "deviceType": "server", "name": "API 主机 A", "x": 40, "y": 40},
                        {"id": "srv-2", "deviceType": "server", "name": "API 主机 B", "x": 220, "y": 40},
                    ],
                    "links": [],
                    "groups": [],
                },
            }
        )["note"]

        # Duplicate wiki-links from n_doc1 -> n_doc2 + embed n_doc1 -> n_sketch
        n_doc1["content"] = {
            "html": "<p>参见 [[接口契约]] 以及再次引用 [[接口契约]]</p>",
            "markdown": "参见 [[接口契约]] 以及再次引用 [[接口契约]]",
            "embeds": [{"sourceNoteId": n_sketch["id"], "type": "sketch", "title": "线框草图"}],
        }
        self.api.save_note(n_doc1)

        # Mount n_doc2 onto TWO nodes of n_topo -> deduplicated `node_mount` edge with combined node labels
        self.api.links_mount_node_note(n_topo["id"], "srv-1", target_note_id=n_doc2["id"])
        self.api.links_mount_node_note(n_topo["id"], "srv-2", target_note_id=n_doc2["id"])

        graph = self.api.links_get_graph()
        self.assertTrue(graph["ok"])
        nodes_by_id = {n["id"]: n for n in graph["nodes"]}
        self.assertEqual(set(nodes_by_id.keys()), {n_doc1["id"], n_doc2["id"], n_sketch["id"], n_topo["id"]})

        self.assertEqual(len(graph["edges"]), 3)
        edge_triples = {(e["source"], e["target"], e["kind"]): e for e in graph["edges"]}
        self.assertIn((n_doc1["id"], n_doc2["id"], "wikilink"), edge_triples)
        self.assertIn((n_doc1["id"], n_sketch["id"], "embed"), edge_triples)
        self.assertIn((n_topo["id"], n_doc2["id"], "node_mount"), edge_triples)
        mount_lbl = edge_triples[(n_topo["id"], n_doc2["id"], "node_mount")]["label"]
        self.assertIn("API 主机 A", mount_lbl)
        self.assertIn("API 主机 B", mount_lbl)

        # Verify linkCount equals incident edges count
        self.assertEqual(nodes_by_id[n_doc1["id"]]["linkCount"], 2)
        self.assertEqual(nodes_by_id[n_doc2["id"]]["linkCount"], 2)
        self.assertEqual(nodes_by_id[n_sketch["id"]]["linkCount"], 1)
        self.assertEqual(nodes_by_id[n_topo["id"]]["linkCount"], 1)

        # Vault lock guard
        self.assertTrue(self.api.lock_vault()["ok"])
        locked_res = self.api.links_get_graph()
        self.assertFalse(locked_res["ok"])
        self.assertEqual(locked_res["code"], "VAULT_LOCKED")

    def test_05_ios_vendored_untouched_domain_line_caps_pure_lf_and_minimalist_copy(self) -> None:
        self.assertEqual(runnote.__version__, "4.5.0")
        self.assertEqual((REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip(), "4.5.0")
        self.assertTrue(issubclass(RunNoteApi, LinksApiMixin))

        # 1. All 6 iOS-vendored files 100% untouched (exact SHA-256 + iOS bundle manifest if sibling repo exists)
        for rel_path, expected_sha in EXPECTED_IOS_VENDORED_SHA256.items():
            fp = REPO_ROOT / rel_path
            self.assertTrue(fp.is_file(), f"Missing vendored file: {rel_path}")
            got_sha = hashlib.sha256(fp.read_bytes()).hexdigest().upper()
            self.assertEqual(got_sha, expected_sha, f"iOS-vendored file was modified: {rel_path}")

        ios_manifest = REPO_ROOT.parent / "runnote-ios" / "scripts" / "web_canvas_bundle.json"
        if ios_manifest.is_file():
            bundle = json.loads(ios_manifest.read_text(encoding="utf-8"))
            for rel, expected_content in bundle.get("files", {}).items():
                dp = REPO_ROOT / "web" / rel
                if dp.is_file():
                    self.assertEqual(dp.read_text(encoding="utf-8"), expected_content)

        # 2. Domain line caps: `links_api.py < 460` lines and all `runnote/domains/*.py < 500` lines
        links_py = REPO_ROOT / "runnote" / "domains" / "links_api.py"
        links_lines = len(links_py.read_text(encoding="utf-8").splitlines())
        self.assertLess(links_lines, 460, f"links_api.py must be < 460 lines, got {links_lines}")

        for df in sorted((REPO_ROOT / "runnote" / "domains").glob("*.py")):
            raw = df.read_bytes()
            self.assertNotIn(b"\r", raw, f"CR byte found in {df.name}")
            n_lines = len(raw.decode("utf-8").splitlines())
            self.assertLess(n_lines, 500, f"runnote/domains/{df.name} must be < 500 lines, got {n_lines}")

        # 3. Pure LF line endings on all new and modified files
        checked_files = [
            REPO_ROOT / "VERSION",
            REPO_ROOT / "runnote" / "__init__.py",
            REPO_ROOT / "runnote" / "api.py",
            REPO_ROOT / "runnote" / "vault_codec.py",
            REPO_ROOT / "runnote" / "domains" / "__init__.py",
            REPO_ROOT / "runnote" / "domains" / "links_api.py",
            REPO_ROOT / "web" / "js" / "editors" / "text" / "wikilinks.js",
            REPO_ROOT / "web" / "js" / "editors" / "text" / "table-tools.js",
            REPO_ROOT / "web" / "js" / "editors" / "text-editor.js",
            REPO_ROOT / "web" / "js" / "editors" / "node-links-companion.js",
            REPO_ROOT / "web" / "js" / "graph_view.js",
            REPO_ROOT / "web" / "js" / "app.js",
            REPO_ROOT / "web" / "js" / "bridge.js",
            REPO_ROOT / "web" / "styles/app.css" if False else REPO_ROOT / "web" / "styles" / "app.css",
            Path(__file__).resolve(),
        ]
        for fp in checked_files:
            self.assertTrue(fp.is_file(), f"Missing {fp}")
            raw = fp.read_bytes()
            self.assertNotIn(b"\r", raw, f"CRLF or bare CR found in {fp.name}")
            self.assertTrue(raw.endswith(b"\n"), f"Missing trailing LF in {fp.name}")

        # 4. Minimalist UI copy & bridge contracts
        te_src = (REPO_ROOT / "web" / "js" / "editors" / "text-editor.js").read_text(encoding="utf-8")
        wl_src = (REPO_ROOT / "web" / "js" / "editors" / "text" / "wikilinks.js").read_text(encoding="utf-8")
        comp_src = (REPO_ROOT / "web" / "js" / "editors" / "node-links-companion.js").read_text(encoding="utf-8")
        graph_src = (REPO_ROOT / "web" / "js" / "graph_view.js").read_text(encoding="utf-8")
        app_src = (REPO_ROOT / "web" / "js" / "app.js").read_text(encoding="utf-8")
        bridge_src = (REPO_ROOT / "web" / "js" / "bridge.js").read_text(encoding="utf-8")

        self.assertIn("<span>关联</span>", te_src)
        self.assertIn("新建并关联", wl_src)
        self.assertIn("rn-wikilink", wl_src)
        self.assertIn("反向链接", comp_src)
        self.assertIn("挂载笔记", comp_src)
        self.assertIn("新建并关联", comp_src)
        self.assertIn("节点 · ", comp_src)
        self.assertIn('data-action="open-graph"', app_src)
        self.assertIn("<span>图谱</span>", app_src)
        self.assertIn("linksGetGraph", graph_src)

        for method in (
            "linksGetNoteRelations",
            "linksMountNodeNote",
            "linksUnmountNodeNote",
            "linksResolveOrCreate",
            "linksGetGraph",
        ):
            self.assertIn(method, bridge_src)


if __name__ == "__main__":
    unittest.main()
