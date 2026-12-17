import http.client
import hashlib
import gzip
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import server
from resource_cache import ReferenceCache
from workspace_store import WorkspaceStore


class GenomeCanvasServerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.external_temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.external_root = Path(self.external_temporary.name)
        self.home_root = self.root / "homes"
        self.home_root.mkdir()
        self.alice_home = self.home_root / "alice"
        self.bob_home = self.home_root / "bob"
        self.alice_home.mkdir()
        self.bob_home.mkdir()
        self.home_sample = self.alice_home / "private.bed"
        self.home_sample.write_bytes(b"chr2\t30\t40\tprivate\n")
        self.nfs_root = self.root / "nfs"
        self.nfs_root.mkdir()
        self.sample = self.root / "sample.bed"
        self.sample.write_bytes(b"chr1\t10\t20\tfeature\n")
        self.indexed = self.root / "variants.vcf.gz"
        self.indexed.write_bytes(b"compressed-placeholder")
        Path(str(self.indexed) + ".tbi").write_bytes(b"index")
        self.hic = self.root / "contacts.hic"
        self.hic.write_bytes(b"HIC-placeholder")
        self.gwas = self.root / "study.hg38.gwas.gz"
        self.gwas.write_bytes(b"bgzf-placeholder")
        Path(str(self.gwas) + ".tbi").write_bytes(b"index")

        self.linked_directory = self.external_root / "linked-directory"
        self.linked_directory.mkdir()
        (self.linked_directory / "signal.bigWig").write_bytes(b"bigwig-placeholder")
        (self.root / "linked-data").symlink_to(self.linked_directory, target_is_directory=True)

        self.linked_bam_target = self.external_root / "reads.bam"
        self.linked_bam_target.write_bytes(b"bam-placeholder")
        Path(str(self.linked_bam_target) + ".bai").write_bytes(b"bam-index")
        (self.root / "linked-reads.bam").symlink_to(self.linked_bam_target)

        self.previous_roots = server.DATA_ROOTS
        self.previous_sessions = server.SESSION_DIR
        self.previous_profiles = server.PROFILE_DIR
        server.DATA_ROOTS = {
            "nfs": {"path": self.nfs_root, "label": "Shared NFS"},
            "test": {"path": self.root, "label": "Test data"},
            "external": {"path": self.external_root, "label": "External data"},
        }
        server.SESSION_DIR = self.root / "sessions"
        server.PROFILE_DIR = self.root / "profiles"

        self.workspace_store = WorkspaceStore(self.root / "workspaces.sqlite3")
        self.httpd = server.GenomeCanvasHTTPServer(
            ("127.0.0.1", 0), server.GenomeCanvasHandler, self.workspace_store, self.home_root
        )
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_address[1]
        self.workspace_cookie = ""
        self.alice_workspace_id = server.home_workspace_id(self.alice_home)
        self.select_workspace(self.alice_workspace_id)

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)
        server.DATA_ROOTS = self.previous_roots
        server.SESSION_DIR = self.previous_sessions
        server.PROFILE_DIR = self.previous_profiles
        self.temporary.cleanup()
        self.external_temporary.cleanup()

    def request(self, method, path, body=None, headers=None):
        headers = dict(headers or {})
        if self.workspace_cookie and "Cookie" not in headers:
            headers["Cookie"] = self.workspace_cookie
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        payload = response.read()
        result = response.status, dict(response.getheaders()), payload
        connection.close()
        return result

    def select_workspace(self, workspace_id):
        body = json.dumps({"id": workspace_id}).encode("utf-8")
        status, headers, payload = self.request(
            "POST",
            "/api/workspaces/select",
            body=body,
            headers={"Content-Type": "application/json", "Content-Length": str(len(body)), "Cookie": ""},
        )
        self.assertEqual(status, 200, payload)
        self.workspace_cookie = headers["Set-Cookie"].split(";", 1)[0]
        return json.loads(payload)["workspace"]

    def test_file_listing_and_index_pairing(self):
        status, _, body = self.request("GET", "/api/files?root=test&path=")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        variants = next(item for item in payload["entries"] if item["name"] == "variants.vcf.gz")
        self.assertTrue(variants["indexed"])
        self.assertEqual(variants["indexName"], "variants.vcf.gz.tbi")

        status, _, body = self.request("GET", "/api/track?root=test&path=variants.vcf.gz")
        self.assertEqual(status, 200)
        track = json.loads(body)["track"]
        self.assertEqual(track["format"], "vcf")
        self.assertTrue(track["indexURL"].endswith("variants.vcf.gz.tbi"))

    def test_data_endpoint_supports_byte_ranges(self):
        status, headers, body = self.request("GET", "/data/test/sample.bed", headers={"Range": "bytes=5-9"})
        self.assertEqual(status, 206)
        self.assertEqual(headers["Content-Range"], "bytes 5-9/19")
        self.assertEqual(body, b"10\t20")

    def test_whole_text_track_is_gzip_encoded_but_ranges_are_not(self):
        large = self.root / "contacts.bedpe"
        content = b"".join(b"chr1\t%d\t%d\tchr1\t%d\t%d\t0.5\n" % (i, i + 10, i + 500, i + 510) for i in range(400))
        large.write_bytes(content)
        status, headers, body = self.request("GET", "/data/test/contacts.bedpe", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Encoding"], "gzip")
        self.assertEqual(headers["Vary"], "Accept-Encoding")
        self.assertEqual(gzip.decompress(body), content)
        self.assertLess(len(body), len(content))
        status, _, body = self.request("GET", "/data/test/contacts.bedpe", headers={
            "Accept-Encoding": "gzip", "If-None-Match": headers["ETag"],
        })
        self.assertEqual(status, 304)
        status, headers, body = self.request("GET", "/data/test/contacts.bedpe", headers={
            "Accept-Encoding": "gzip", "Range": "bytes=0-9",
        })
        self.assertEqual(status, 206)
        self.assertNotIn("Content-Encoding", headers)
        self.assertEqual(body, content[:10])
        status, headers, body = self.request("GET", "/data/test/contacts.bedpe")
        self.assertNotIn("Content-Encoding", headers)
        self.assertEqual(body, content)
        # Already-compressed binary formats are never re-encoded.
        status, headers, _ = self.request("GET", "/data/test/variants.vcf.gz", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(status, 200)
        self.assertNotIn("Content-Encoding", headers)

    def test_bundled_fonts_are_served_immutable_and_confined(self):
        status, headers, body = self.request("GET", "/vendor/fonts/manrope-latin-wght-normal.woff2", headers={"Cookie": ""})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "font/woff2")
        self.assertIn("immutable", headers["Cache-Control"])
        self.assertEqual(body[:4], b"wOF2")
        for path in ("/vendor/fonts/missing.woff2", "/vendor/fonts/..%2F..%2Fserver.py", "/vendor/fonts/manrope.LICENSE"):
            status, _, _ = self.request("GET", path)
            self.assertEqual(status, 404, path)

    def test_large_json_responses_are_gzip_encoded(self):
        for index in range(60):
            (self.root / "track-{:03d}.bed".format(index)).write_bytes(b"chr1\t1\t2\n")
        status, headers, body = self.request("GET", "/api/files?root=test&path=", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Encoding"], "gzip")
        names = [item["name"] for item in json.loads(gzip.decompress(body))["entries"]]
        self.assertIn("track-059.bed", names)
        status, headers, body = self.request("GET", "/api/health", headers={"Accept-Encoding": "gzip"})
        self.assertNotIn("Content-Encoding", headers)
        self.assertTrue(json.loads(body)["ok"])

    def test_static_compression_and_conditional_requests(self):
        status, headers, body = self.request("GET", "/app.js?v=test", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Encoding"], "gzip")
        self.assertEqual(gzip.decompress(body), (server.APP_DIR / "app.js").read_bytes())
        self.assertIn("immutable", headers["Cache-Control"])
        status, _, body = self.request("GET", "/app.js?v=test", headers={
            "Accept-Encoding": "gzip", "If-None-Match": headers["ETag"],
        })
        self.assertEqual(status, 304)
        self.assertEqual(body, b"")
        status, headers, body = self.request("GET", "/app.js", headers={"Accept-Encoding": "gzip;q=0"})
        self.assertNotIn("Content-Encoding", headers)
        self.assertEqual(headers["Cache-Control"], "no-cache")

    def test_cached_reference_range_does_not_require_workspace(self):
        reference_root = self.root / "references"
        reference_root.mkdir()
        (reference_root / "sequence.2bit").write_bytes(b"0123456789")
        (reference_root / "manifest.json").write_text(json.dumps({
            "assets": {"sequence.2bit": {"file": "sequence.2bit"}},
        }))
        previous_cache = server.REFERENCE_CACHE
        try:
            server.REFERENCE_CACHE = ReferenceCache(reference_root)
            status, headers, body = self.request("GET", "/reference/sequence.2bit", headers={
                "Range": "bytes=3-6", "Cookie": "",
            })
            self.assertEqual(status, 206)
            self.assertEqual(headers["Content-Range"], "bytes 3-6/10")
            self.assertEqual(body, b"3456")
            status, _, _ = self.request("GET", "/reference/../workspaces.sqlite3", headers={"Cookie": ""})
            self.assertEqual(status, 404)
        finally:
            server.REFERENCE_CACHE = previous_cache

    def test_workspace_scoped_data_range_does_not_require_cookie(self):
        path = "/data/{}/test/sample.bed".format(self.alice_workspace_id)
        status, headers, body = self.request(
            "GET",
            path,
            headers={"Range": "bytes=5-9", "Cookie": ""},
        )
        self.assertEqual(status, 206)
        self.assertEqual(headers["Content-Range"], "bytes 5-9/19")
        self.assertEqual(body, b"10\t20")

    def test_deleted_workspace_scoped_shared_data_still_supports_ranges(self):
        path = "/data/manual-000000000000000000/test/sample.bed"
        status, headers, body = self.request(
            "GET",
            path,
            headers={"Range": "bytes=5-9", "Cookie": ""},
        )
        self.assertEqual(status, 206)
        self.assertEqual(headers["Content-Range"], "bytes 5-9/19")
        self.assertEqual(body, b"10\t20")

    def test_legacy_shared_data_range_does_not_require_cookie(self):
        status, _, body = self.request(
            "GET",
            "/data/test/sample.bed",
            headers={"Range": "bytes=0-2", "Cookie": ""},
        )
        self.assertEqual(status, 206)
        self.assertEqual(body, b"chr")

    def test_legacy_home_data_range_without_cookie_requires_workspace(self):
        home_root_id = hashlib.sha256(str(self.alice_home).encode("utf-8")).hexdigest()[:12]
        status, _, body = self.request(
            "GET",
            "/data/{}/private.bed".format(home_root_id),
            headers={"Range": "bytes=0-2", "Cookie": ""},
        )
        self.assertEqual(status, 409)
        self.assertTrue(json.loads(body)["workspaceRequired"])

    def test_hic_file_is_listed_and_configured_as_an_interaction_track(self):
        status, _, body = self.request("GET", "/api/files?root=test&path=")
        self.assertEqual(status, 200)
        hic = next(item for item in json.loads(body)["entries"] if item["name"] == "contacts.hic")
        self.assertEqual(hic["format"], "hic")
        self.assertEqual(hic["trackType"], "interact")

        status, _, body = self.request("GET", "/api/track?root=test&path=contacts.hic")
        self.assertEqual(status, 200)
        track = json.loads(body)["track"]
        self.assertEqual(track["format"], "hic")
        self.assertEqual(track["type"], "interact")

    def test_indexed_gwas_is_configured_as_regional_manhattan_track(self):
        status, _, body = self.request("GET", "/api/files?root=test&path=")
        self.assertEqual(status, 200)
        gwas = next(item for item in json.loads(body)["entries"] if item["name"] == "study.hg38.gwas.gz")
        self.assertEqual(gwas["format"], "gwas")
        self.assertTrue(gwas["indexed"])

        # LD wiring depends on the deployment's private ldReferenceHg19 setting.
        ld_settings = {"ldReferenceHg19": {"label": "Test panel", "maxWindow": 1000000}}
        with mock.patch.dict(server.SETTINGS, ld_settings):
            status, _, body = self.request("GET", "/api/track?root=test&path=study.hg38.gwas.gz")
        self.assertEqual(status, 200)
        track = json.loads(body)["track"]
        self.assertEqual(track["ldLabel"], "Test panel")
        self.assertEqual(track["type"], "gwas")
        self.assertEqual(track["format"], "gwas")
        self.assertEqual(track["height"], 220)
        self.assertEqual(track["visibilityWindow"], 50000000)
        self.assertTrue(track["genomeCanvasManhattan"])
        self.assertEqual(track["significancePValue"], 5e-8)
        self.assertEqual(track["ldEndpoint"], "api/gwas-ld")
        self.assertTrue(track["indexURL"].endswith("study.hg38.gwas.gz.tbi"))

    def test_plink_ld_output_is_parsed_and_clamped(self):
        text = (
            "#CHROM_A\tPOS_A\tID_A\tREF_A\tALT1_A\tCHROM_B\tPOS_B\tID_B\tREF_B\tALT1_B\tUNPHASED_R2\n"
            "6\t100\trsLead\tA\tG\t6\t100\trsLead\tA\tG\t1\n"
            "6\t100\trsLead\tA\tG\t6\t125\trsOther\tC\tT\t0.625\n"
            "6\t100\trsLead\tA\tG\t6\t250\trsOutside\tC\tG\t1.2\n"
        )
        records = server.parse_plink_ld_output(text, 90, 200)
        self.assertEqual(records, [
            {"position": 100, "id": "rsLead", "ref": "A", "alt": "G", "r2": 1.0},
            {"position": 125, "id": "rsOther", "ref": "C", "alt": "T", "r2": 0.625},
        ])

    def test_ucsc_trackdb_is_normalized_without_browser_side_parsing(self):
        text = """
track parent
shortLabel Signal group
compositeTrack on

track sampleSignal
parent parent on
shortLabel Sample signal
longLabel Sample bigWig signal
type bigWig
bigDataUrl files/sample.bigWig
subGroups biosample=Heart assay=RNA_seq
"""
        records = server.parse_ucsc_records(text, "track")
        for record in records:
            record["_base_url"] = "https://example.org/hg38/trackDb.txt"
        payload = server.normalize_ucsc_trackdb(records, "https://example.org/hub.txt")
        self.assertEqual(len(payload["tracks"]), 1)
        track = payload["tracks"][0]
        self.assertEqual(track["url"], "https://example.org/hg38/files/sample.bigWig")
        self.assertEqual(track["format"], "bigwig")
        self.assertEqual(track["hubGroup"], "Signal group")
        self.assertEqual(track["sample"], "Heart")
        self.assertEqual(track["assay"], "RNA seq")

    def test_public_hub_proxy_rejects_private_network_targets(self):
        with self.assertRaises(ValueError):
            server.validate_public_url("http://127.0.0.1:8000/private-hub.json")

    def test_share_session_round_trip(self):
        session = {"genome": "hg38", "locus": "chr1:1-100", "tracks": []}
        body = json.dumps(session).encode("utf-8")
        status, _, created = self.request("POST", "/api/sessions", body=body, headers={"Content-Type": "application/json", "Content-Length": str(len(body))})
        self.assertEqual(status, 201)
        session_id = json.loads(created)["id"]

        status, _, restored = self.request("GET", "/api/sessions/{}".format(session_id))
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(restored), session)

    def test_favorite_profile_save_list_load_and_delete(self):
        profile = {
            "name": "Smooth signal view",
            "state": {
                "reference": {"id": "hg38"},
                "locus": "chr1:10-100",
                "tracks": [{"name": "Signal", "type": "wig", "height": 120, "color": "#778899"}],
                "genomeCanvasHighlights": [{"chr": "chr1", "start": 20, "end": 30, "color": "#f2c94c"}],
            },
        }
        body = json.dumps(profile).encode("utf-8")
        status, _, created = self.request("POST", "/api/profiles", body=body, headers={"Content-Type": "application/json", "Content-Length": str(len(body))})
        self.assertEqual(status, 201)
        profile_id = json.loads(created)["profile"]["id"]

        status, _, listing = self.request("GET", "/api/profiles")
        self.assertEqual(status, 200)
        summary = json.loads(listing)["profiles"][0]
        self.assertEqual(summary["name"], "Smooth signal view")
        self.assertEqual(summary["trackCount"], 1)
        self.assertEqual(summary["highlightCount"], 1)

        status, _, loaded = self.request("GET", "/api/profiles/{}".format(profile_id))
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(loaded)["state"]["tracks"][0]["height"], 120)

        status, _, _ = self.request("DELETE", "/api/profiles/{}".format(profile_id))
        self.assertEqual(status, 200)
        status, _, _ = self.request("GET", "/api/profiles/{}".format(profile_id))
        self.assertEqual(status, 404)

    def test_favorite_profiles_are_isolated_by_workspace(self):
        def save(workspace_id, locus):
            self.select_workspace(workspace_id)
            body = json.dumps({
                "name": "My view",
                "state": {"genome": "hg38", "locus": locus, "tracks": []},
            }).encode("utf-8")
            headers = {
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
            }
            return self.request("POST", "/api/profiles", body=body, headers=headers)

        alice_id = server.home_workspace_id(self.alice_home)
        bob_id = server.home_workspace_id(self.bob_home)
        self.assertEqual(save(alice_id, "chr1:1-10")[0], 201)
        self.assertEqual(save(bob_id, "chr2:1-10")[0], 201)

        self.select_workspace(alice_id)
        status, _, alice_listing = self.request("GET", "/api/profiles")
        self.assertEqual(status, 200)
        alice_payload = json.loads(alice_listing)
        self.assertEqual(alice_payload["user"], "alice")
        self.assertEqual([item["locus"] for item in alice_payload["profiles"]], ["chr1:1-10"])

        self.select_workspace(bob_id)
        status, _, bob_listing = self.request("GET", "/api/profiles")
        self.assertEqual(status, 200)
        bob_payload = json.loads(bob_listing)
        self.assertEqual(bob_payload["user"], "bob")
        self.assertEqual([item["locus"] for item in bob_payload["profiles"]], ["chr2:1-10"])

        profile_id = bob_payload["profiles"][0]["id"]
        self.select_workspace(alice_id)
        status, _, alice_profile = self.request("GET", "/api/profiles/{}".format(profile_id))
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(alice_profile)["state"]["locus"], "chr1:1-10")

    def test_home_workspace_uses_its_home_as_default(self):
        status, _, config = self.request("GET", "/api/config")
        self.assertEqual(status, 200)
        payload = json.loads(config)
        self.assertEqual(payload["user"], "alice")
        roots = {item["id"]: item["label"] for item in payload["roots"]}
        self.assertEqual(roots[payload["defaultFileRoot"]], "alice Home")
        self.assertEqual(payload["defaultFilePath"], "")
        self.assertIn("Shared NFS", roots.values())
        self.assertIn("Test data", roots.values())
        self.assertIn("External data", roots.values())

    def test_manual_workspace_defaults_to_shared_nfs(self):
        body = json.dumps({"name": "Shared project"}).encode("utf-8")
        status, headers, created = self.request(
            "POST", "/api/workspaces", body=body,
            headers={"Content-Type": "application/json", "Content-Length": str(len(body))},
        )
        self.assertEqual(status, 201)
        self.workspace_cookie = headers["Set-Cookie"].split(";", 1)[0]
        status, _, config = self.request("GET", "/api/config")
        payload = json.loads(config)
        roots = {item["id"]: item["label"] for item in payload["roots"]}
        self.assertEqual(payload["user"], "Shared project")
        self.assertEqual(roots[payload["defaultFileRoot"]], "Shared NFS")

    def test_config_requires_a_workspace_cookie(self):
        status, _, body = self.request("GET", "/api/config", headers={"Cookie": ""})
        self.assertEqual(status, 409)
        self.assertTrue(json.loads(body)["workspaceRequired"])

    def test_workspace_switch_takes_effect_on_same_keep_alive_connection(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        connection.request("GET", "/api/config", headers={"Cookie": self.workspace_cookie})
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(response.read())["workspaceId"], self.alice_workspace_id)

        bob_id = server.home_workspace_id(self.bob_home)
        body = json.dumps({"id": bob_id}).encode("utf-8")
        connection.request(
            "POST",
            "/api/workspaces/select",
            body=body,
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
                "Cookie": self.workspace_cookie,
            },
        )
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        response.read()
        bob_cookie = response.getheader("Set-Cookie").split(";", 1)[0]

        connection.request("GET", "/api/config", headers={"Cookie": bob_cookie})
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(response.read())["workspaceId"], bob_id)
        connection.close()

    def test_rejected_post_body_does_not_corrupt_keep_alive_connection(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        body = json.dumps({"name": "Not saved", "state": {"tracks": []}}).encode("utf-8")
        connection.request(
            "POST",
            "/api/profiles",
            body=body,
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
                "Cookie": "",
            },
        )
        response = connection.getresponse()
        self.assertEqual(response.status, 409)
        self.assertTrue(json.loads(response.read())["workspaceRequired"])

        connection.request("GET", "/api/workspaces")
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertIn("workspaces", json.loads(response.read()))
        connection.close()

    def test_refsnp_json_resolves_hg38_and_hg19_coordinates(self):
        record = {
            "primary_snapshot_data": {
                "placements_with_allele": [
                    {
                        "seq_id": "NC_000008.11",
                        "placement_annot": {
                            "seq_type": "refseq_chromosome",
                            "seq_id_traits_by_assembly": [{"assembly_name": "GRCh38.p14"}],
                        },
                        "alleles": [{"allele": {"spdi": {"position": 19962212, "deleted_sequence": "C"}}}],
                    },
                    {
                        "seq_id": "NC_000008.10",
                        "placement_annot": {
                            "seq_type": "refseq_chromosome",
                            "seq_id_traits_by_assembly": [{"assembly_name": "GRCh37.p13"}],
                        },
                        "alleles": [{"allele": {"spdi": {"position": 19819723, "deleted_sequence": "C"}}}],
                    },
                ]
            }
        }
        self.assertEqual(server.refsnp_location(record, "hg38")["position"], 19962213)
        self.assertEqual(server.refsnp_location(record, "hg19")["position"], 19819724)

    def test_home_workspace_can_be_hidden_and_restored_without_deleting_home(self):
        bob_id = server.home_workspace_id(self.bob_home)
        status, _, _ = self.request("DELETE", "/api/workspaces/{}".format(bob_id))
        self.assertEqual(status, 200)
        self.assertTrue(self.bob_home.is_dir())
        status, _, listing = self.request("GET", "/api/workspaces")
        payload = json.loads(listing)
        self.assertNotIn(bob_id, [item["id"] for item in payload["workspaces"]])
        self.assertIn(bob_id, [item["id"] for item in payload["hiddenHomeWorkspaces"]])

        body = json.dumps({"id": bob_id}).encode("utf-8")
        status, _, _ = self.request(
            "POST", "/api/workspaces/restore", body=body,
            headers={"Content-Type": "application/json", "Content-Length": str(len(body))},
        )
        self.assertEqual(status, 200)
        status, _, listing = self.request("GET", "/api/workspaces")
        self.assertIn(bob_id, [item["id"] for item in json.loads(listing)["workspaces"]])

    def test_public_hub_tracks_are_filtered_and_paginated(self):
        result = {
            "kind": "ucsc",
            "tracks": [
                {"name": "Heart RNA", "assay": "RNA-seq"},
                {"name": "Liver ATAC", "assay": "ATAC-seq"},
                {"name": "Heart ATAC", "assay": "ATAC-seq"},
            ],
            "skipped": 4,
        }
        page = server.paginate_public_hub(result, "heart", 0, 20)
        self.assertEqual(page["total"], 2)
        self.assertEqual([track["name"] for track in page["tracks"]], ["Heart RNA", "Heart ATAC"])
        self.assertFalse(page["hasMore"])

    def test_path_traversal_is_rejected(self):
        with self.assertRaises(PermissionError):
            server.resolve_data_path("test", "../outside.bam")

    def test_filesystem_root_contains_absolute_paths(self):
        self.assertTrue(server.within_root(Path("/home/quanyiz"), Path("/")))

    def test_display_path_with_leading_slash_is_root_relative(self):
        self.assertEqual(server.resolve_data_path("test", "/sample.bed"), self.sample)

    def test_igv_shadow_host_is_not_hidden_as_empty(self):
        stylesheet = (server.APP_DIR / "styles.css").read_text(encoding="utf-8")
        self.assertNotIn("#igv-container:empty", stylesheet)

    def test_hidden_attribute_always_removes_dialog_states_from_layout(self):
        stylesheet = (server.APP_DIR / "styles.css").read_text(encoding="utf-8")
        self.assertIn("[hidden] { display: none !important; }", stylesheet)

    def test_symbolic_link_directory_can_be_browsed(self):
        status, _, body = self.request("GET", "/api/files?root=test&path=")
        self.assertEqual(status, 200)
        linked = next(item for item in json.loads(body)["entries"] if item["name"] == "linked-data")
        self.assertEqual(linked["kind"], "directory")
        self.assertTrue(linked["symlink"])

        status, _, body = self.request("GET", "/api/files?root=test&path=linked-data")
        self.assertEqual(status, 200)
        self.assertIn("signal.bigWig", [item["name"] for item in json.loads(body)["entries"]])

    def test_symbolic_link_track_uses_target_index(self):
        status, _, body = self.request("GET", "/api/track?root=test&path=linked-reads.bam")
        self.assertEqual(status, 200)
        track = json.loads(body)["track"]
        self.assertEqual(track["format"], "bam")
        self.assertEqual(track["url"], "/data/{}/test/linked-reads.bam".format(self.alice_workspace_id))
        self.assertEqual(track["indexURL"], "/data/{}/external/reads.bam.bai".format(self.alice_workspace_id))

    def test_external_symlink_and_target_index_work_with_only_one_visible_root(self):
        server.DATA_ROOTS = {"test": {"path": self.root, "label": "Test data"}}

        status, _, body = self.request("GET", "/api/files?root=test&path=linked-data")
        self.assertEqual(status, 200)
        self.assertIn("signal.bigWig", [item["name"] for item in json.loads(body)["entries"]])

        status, _, body = self.request("GET", "/api/track?root=test&path=linked-reads.bam")
        self.assertEqual(status, 200)
        index_url = json.loads(body)["track"]["indexURL"]
        self.assertEqual(
            index_url,
            "/data/{}/test/linked-reads.bam?companion=reads.bam.bai".format(self.alice_workspace_id),
        )

        status, _, body = self.request("GET", index_url, headers={"Range": "bytes=0-2"})
        self.assertEqual(status, 206)
        self.assertEqual(body, b"bam")

    def shared_tracks(self):
        status, _, body = self.request("GET", "/api/shared-tracks?refresh=1")
        self.assertEqual(status, 200, body)
        return json.loads(body)["tracks"]

    def hide_shared(self, root, path):
        body = json.dumps({"root": root, "path": path}).encode("utf-8")
        return self.request("POST", "/api/shared-tracks/hide", body=body,
                            headers={"Content-Type": "application/json", "Content-Length": str(len(body))})

    def test_loaded_tracks_are_shared_with_every_workspace(self):
        status, _, _ = self.request("GET", "/api/track?root=test&path=variants.vcf.gz&genome=hg38")
        self.assertEqual(status, 200)
        status, _, _ = self.request("GET", "/api/track?root=test&path=sample.bed&genome=mm10")
        self.assertEqual(status, 200)
        # a Home folder is private: not shared
        alice_home_root = next(root_id for root_id, item in server.data_roots_for_workspace(
            server.find_workspace(self.workspace_store, self.alice_workspace_id, self.home_root)).items()
            if item["path"] == self.alice_home)
        status, _, _ = self.request("GET", "/api/track?root={}&path=private.bed".format(alice_home_root))
        self.assertEqual(status, 200)

        tracks = self.shared_tracks()
        self.assertEqual(sorted(item["path"] for item in tracks), ["sample.bed", "variants.vcf.gz"])
        variants = next(item for item in tracks if item["path"] == "variants.vcf.gz")
        self.assertEqual((variants["format"], variants["genomes"], variants["rootLabel"]), ("vcf", ["hg38"], "Test data"))
        self.assertEqual((variants["ownerName"], variants["users"], variants["mine"]), ("alice", ["alice"], True))

        self.select_workspace(server.home_workspace_id(self.bob_home))
        status, _, _ = self.request("GET", "/api/track?root=test&path=variants.vcf.gz&genome=hg19")
        self.assertEqual(status, 200)
        variants = next(item for item in self.shared_tracks() if item["path"] == "variants.vcf.gz")
        self.assertEqual((variants["ownerName"], variants["users"], variants["mine"], variants["loadedByMe"]),
                         ("alice", ["alice", "bob"], False, True))
        self.assertEqual((variants["genomes"], variants["loads"]), (["hg38", "hg19"], 2))
        # only the workspace that shared it first may take it off the list
        status, _, body = self.hide_shared("test", "variants.vcf.gz")
        self.assertEqual(status, 403, body)

    def test_shared_tracks_follow_their_files(self):
        for name in ("sample.bed", "contacts.hic"):
            status, _, _ = self.request("GET", "/api/track?root=test&path={}".format(name))
            self.assertEqual(status, 200)
        before = next(item for item in self.shared_tracks() if item["path"] == "sample.bed")

        self.sample.write_bytes(b"chr1\t10\t20\tfeature\nchr1\t30\t40\tnew\n")  # rewritten by its author
        self.hic.unlink()  # deleted
        tracks = self.shared_tracks()
        self.assertEqual([item["path"] for item in tracks], ["sample.bed"])
        self.assertEqual(tracks[0]["size"], self.sample.stat().st_size)
        self.assertGreaterEqual(tracks[0]["updatedAt"], before["updatedAt"])

        status, _, body = self.hide_shared("test", "sample.bed")
        self.assertEqual(status, 200, body)
        self.assertEqual(self.shared_tracks(), [])
        # loading it again shares it again
        status, _, _ = self.request("GET", "/api/track?root=test&path=sample.bed")
        self.assertEqual([item["path"] for item in self.shared_tracks()], ["sample.bed"])

    def test_saved_views_seed_the_shared_list(self):
        server.SESSION_DIR.mkdir(parents=True, exist_ok=True)
        view = {"reference": {"id": "hg38"}, "tracks": [
            {"type": "sequence"},
            {"url": "http://lab:8892/genome-canvas/data/{}/test/sample.bed".format(self.alice_workspace_id)},
            {"url": "/data/test/variants.vcf.gz", "indexURL": "/data/test/variants.vcf.gz.tbi"},
            {"url": "/data/test/gone.bw"},
            {"url": "https://example.org/public.bw"},
        ]}
        (server.SESSION_DIR / "abcdefgh.json").write_text(json.dumps({"createdAt": "2026-08-24T22:56:39+00:00", "state": view}))
        self.assertEqual(server.seed_shared_tracks(self.workspace_store, self.home_root), 2)
        self.assertEqual(server.seed_shared_tracks(self.workspace_store, self.home_root), 2)  # idempotent
        tracks = {item["path"]: item for item in self.shared_tracks()}
        self.assertEqual(sorted(tracks), ["sample.bed", "variants.vcf.gz"])
        self.assertEqual((tracks["sample.bed"]["ownerName"], tracks["sample.bed"]["genomes"]), ("alice", ["hg38"]))
        self.assertEqual((tracks["variants.vcf.gz"]["ownerName"], tracks["variants.vcf.gz"]["loads"]), ("", 0))
        # a file from a link nobody owns may be taken off the list by anyone; alice's stays hers
        self.select_workspace(server.home_workspace_id(self.bob_home))
        tracks = {item["path"]: item for item in self.shared_tracks()}
        self.assertEqual((tracks["variants.vcf.gz"]["removable"], tracks["sample.bed"]["removable"]), (True, False))
        status, _, body = self.hide_shared("test", "sample.bed")
        self.assertEqual(status, 403, body)
        status, _, body = self.hide_shared("test", "variants.vcf.gz")
        self.assertEqual(status, 200, body)
        server.seed_shared_tracks(self.workspace_store, self.home_root)  # the saved link does not bring it back
        self.assertEqual([item["path"] for item in self.shared_tracks()], ["sample.bed"])


    def post_json(self, path, payload):
        body = json.dumps(payload).encode("utf-8")
        return self.request("POST", path, body=body, headers={"Content-Type": "application/json", "Content-Length": str(len(body))})

    def tracksets(self):
        status, _, body = self.request("GET", "/api/tracksets")
        self.assertEqual(status, 200, body)
        return json.loads(body)["tracksets"]

    def test_tracksets_group_shared_files_for_everyone(self):
        (self.root / "a.bigWig").write_bytes(b"bigwig-a")
        (self.root / "b.bw").write_bytes(b"bigwig-b")
        members = [{"root": "test", "path": "a.bigWig", "name": "Cell A", "color": "rgb(255,128,128)"},
                   {"root": "test", "path": "/b.bw", "color": "javascript:alert(1)"}]
        status, _, body = self.post_json("/api/tracksets", {"name": "Layered signal", "mode": "overlay", "genome": "hg38", "members": members})
        self.assertEqual(status, 201, body)
        made = json.loads(body)["trackset"]
        self.assertEqual((made["name"], made["mode"], made["genome"], made["mine"], made["ownerName"]),
                         ("Layered signal", "overlay", "hg38", True, "alice"))
        self.assertEqual([(m["path"], m["name"], m.get("color"), m["format"]) for m in made["members"]],
                         [("a.bigWig", "Cell A", "rgb(255,128,128)", "bigwig"), ("b.bw", "b.bw", None, "bigwig")])

        # only signal files overlay; Home folders stay private
        status, _, body = self.post_json("/api/tracksets", {"name": "Mixed", "mode": "overlay", "members": [{"root": "test", "path": "sample.bed"}]})
        self.assertEqual(status, 400, body)
        status, _, _ = self.post_json("/api/tracksets", {"name": "Mixed", "mode": "separate", "members": [{"root": "test", "path": "sample.bed"}]})
        self.assertEqual(status, 201)
        alice_home_root = next(root_id for root_id, item in server.data_roots_for_workspace(
            server.find_workspace(self.workspace_store, self.alice_workspace_id, self.home_root)).items()
            if item["path"] == self.alice_home)
        status, _, body = self.post_json("/api/tracksets", {"name": "Private", "members": [{"root": alice_home_root, "path": "private.bed"}]})
        self.assertEqual(status, 400, body)

        # everyone sees it; only alice changes or deletes it
        self.select_workspace(server.home_workspace_id(self.bob_home))
        listed = {item["name"]: item for item in self.tracksets()}
        self.assertEqual(sorted(listed), ["Layered signal", "Mixed"])
        self.assertFalse(listed["Layered signal"]["mine"])
        status, _, _ = self.post_json("/api/tracksets/{}".format(made["id"]), {"name": "Mine now", "members": members})
        self.assertEqual(status, 403)
        status, _, _ = self.request("DELETE", "/api/tracksets/{}".format(made["id"]))
        self.assertEqual(status, 403)

        self.select_workspace(self.alice_workspace_id)
        status, _, body = self.post_json("/api/tracksets/{}".format(made["id"]), {"name": "Layered H3K27ac", "mode": "separate", "members": members[:1]})
        self.assertEqual(status, 200, body)
        self.assertEqual((json.loads(body)["trackset"]["name"], len(json.loads(body)["trackset"]["members"])), ("Layered H3K27ac", 1))

        # members follow their files: a set whose files are all gone is not listed
        (self.root / "a.bigWig").unlink()
        self.assertEqual([item["name"] for item in self.tracksets()], ["Mixed"])
        mixed = self.tracksets()[0]
        status, _, _ = self.request("DELETE", "/api/tracksets/{}".format(mixed["id"]))
        self.assertEqual(status, 200)
        self.assertEqual(self.tracksets(), [])

    def test_favorites_can_be_shared_with_the_lab(self):
        state = {"genome": "hg38", "locus": "chr1:1-10", "tracks": [{"name": "Signal", "type": "wig"}]}
        status, _, body = self.post_json("/api/profiles", {"name": "Alice view", "state": state})
        self.assertEqual(status, 201, body)
        profile = json.loads(body)["profile"]
        self.assertFalse(profile["shared"])

        bob_id = server.home_workspace_id(self.bob_home)
        self.select_workspace(bob_id)
        status, _, body = self.request("GET", "/api/profiles")
        self.assertEqual(json.loads(body)["shared"], [])

        self.select_workspace(self.alice_workspace_id)
        status, _, body = self.post_json("/api/profiles/{}/share".format(profile["id"]), {"shared": True})
        self.assertEqual(status, 200, body)
        self.assertTrue(json.loads(body)["profile"]["shared"])
        # saving it again keeps it shared
        status, _, body = self.post_json("/api/profiles", {"name": "Alice view", "state": dict(state, locus="chr1:5-50")})
        self.assertTrue(json.loads(body)["profile"]["shared"])
        status, _, body = self.request("GET", "/api/profiles")
        self.assertEqual(json.loads(body)["shared"], [])  # not listed again for its own workspace

        self.select_workspace(bob_id)
        status, _, body = self.request("GET", "/api/profiles")
        shared = json.loads(body)["shared"]
        self.assertEqual([(item["name"], item["ownerName"], item["locus"]) for item in shared], [("Alice view", "alice", "chr1:5-50")])
        status, _, body = self.request("GET", "/api/shared-profiles/{}/{}".format(shared[0]["ownerKey"], shared[0]["id"]))
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["state"]["locus"], "chr1:5-50")
        # bob cannot change alice's Favorite
        status, _, _ = self.post_json("/api/profiles/{}/share".format(profile["id"]), {"shared": False})
        self.assertEqual(status, 404)

        self.select_workspace(self.alice_workspace_id)
        self.post_json("/api/profiles/{}/share".format(profile["id"]), {"shared": False})
        self.select_workspace(bob_id)
        status, _, _ = self.request("GET", "/api/shared-profiles/{}/{}".format(shared[0]["ownerKey"], shared[0]["id"]))
        self.assertEqual(status, 404)


    def test_track_payload_names_its_build(self):
        (self.root / "peaks.hg19.bed").write_text("chr1\t10\t20\n")
        status, _, body = self.request("GET", "/api/track?root=test&path=peaks.hg19.bed&genome=hg38")
        self.assertEqual(status, 200, body)
        payload = json.loads(body)
        self.assertEqual((payload["build"]["build"], payload["file"]), ("hg19", {"root": "test", "path": "peaks.hg19.bed"}))
        self.assertIn("liftover", payload["build"])
        status, _, body = self.request("GET", "/api/track?root=test&path=sample.bed&genome=hg38")
        self.assertIsNone(json.loads(body)["build"])

    def test_locuscompare_catalog_and_bad_requests(self):
        status, _, body = self.request("GET", "/api/locuscompare/sources")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertIn("sources", payload)
        self.assertIn("populations", payload["ld"])
        status, _, body = self.request("GET", "/api/locuscompare?track=https://example.org/x.gwas.gz&chrom=chr1&start=1&end=10")
        self.assertEqual(status, 400)
        self.assertIn("data folders", json.loads(body)["error"])

    def test_liftover_status_and_bad_requests(self):
        status, _, body = self.request("GET", "/api/liftover")
        self.assertEqual(status, 200, body)
        self.assertIn("pairs", json.loads(body))
        status, _, body = self.post_json("/api/liftover/regions", {"from": "hg19", "to": "nope", "text": "chr1:1-10"})
        self.assertEqual(status, 400, body)
        status, _, _ = self.request("GET", "/api/liftover/jobs/abcdef123456")
        self.assertEqual(status, 404)

    # ------------------------------------------------------------ /data/ serves tracks, never other files

    def test_data_serves_every_track_index_and_region_table_format(self):
        folder = self.root / "formats"
        folder.mkdir()
        for suffix in server.TRACK_SUFFIXES + server.INDEX_SUFFIXES + server.REGION_TABLE_SUFFIXES:
            name = "file" + suffix.upper() if suffix == ".bed" else "file" + suffix  # suffixes match in any case
            (folder / name).write_bytes(b"0123456789")
            for url in ("/data/test/formats/" + name, "/data/{}/test/formats/{}".format(self.alice_workspace_id, name)):
                status, headers, body = self.request("GET", url, headers={"Range": "bytes=2-4"})
                self.assertEqual((status, body), (206, b"234"), url)
                self.assertNotIn(headers["Content-Type"], ("text/html", "image/svg+xml"))
        # a link with no extension to a track file is served (it is listed too), and so are the target's indexes
        (self.root / "genome-link").symlink_to(self.linked_bam_target)
        status, _, body = self.request("GET", "/data/test/genome-link")
        self.assertEqual((status, body), (200, b"bam-placeholder"))
        status, _, body = self.request("GET", "/data/test/genome-link?companion=reads.bam.bai")
        self.assertEqual((status, body), (200, b"bam-index"))
        # a file in a Home folder, through the workspace's own URL
        home_id = hashlib.sha256(str(self.alice_home).encode("utf-8")).hexdigest()[:12]
        status, _, body = self.request("GET", "/data/{}/{}/private.bed".format(self.alice_workspace_id, home_id))
        self.assertEqual((status, body), (200, b"chr2\t30\t40\tprivate\n"))

    def test_data_refuses_private_state_databases_dot_files_and_other_files(self):
        state = self.root / "state-folder"
        (state / "sessions").mkdir(parents=True)
        (state / "sessions" / "view.bed").write_bytes(b"secret")
        (self.root / ".ssh").mkdir()
        (self.root / ".ssh" / "id_rsa.txt").write_bytes(b"secret")
        (self.root / ".hidden.bed").write_bytes(b"secret")
        (self.root / "site.env").write_bytes(b"secret")
        (self.root / "notes.json").write_bytes(b"secret")
        (self.root / "page.html").write_bytes(b"<script>secret</script>")
        (self.root / "backup.sqlite3.gz").write_bytes(b"secret")
        (self.alice_home / ".config").mkdir()
        (self.alice_home / ".config" / "token.bed").write_bytes(b"secret")
        # links with a track's name to a database, a dot-folder and the state folder
        (self.root / "db.bed").symlink_to(self.root / "workspaces.sqlite3")
        (self.root / "key.bed").symlink_to(self.root / ".ssh" / "id_rsa.txt")
        (self.root / "view.bed").symlink_to(state / "sessions" / "view.bed")
        home_id = hashlib.sha256(str(self.alice_home).encode("utf-8")).hexdigest()[:12]
        refused = [
            "/data/test/workspaces.sqlite3", "/data/test/backup.sqlite3.gz", "/data/test/.ssh/id_rsa.txt",
            "/data/test/%2Essh/id_rsa.txt", "/data/test/.hidden.bed", "/data/test/site.env", "/data/test/notes.json",
            "/data/test/page.html", "/data/test/db.bed", "/data/test/key.bed", "/data/test/view.bed",
            "/data/test/state-folder/sessions/view.bed", "/data/test/linked-data/../.ssh/id_rsa.txt",
            "/data/{}/test/workspaces.sqlite3".format(self.alice_workspace_id),
            "/data/{}/test/key.bed".format(self.alice_workspace_id),
            "/data/{}/{}/.config/token.bed".format(self.alice_workspace_id, home_id),
        ]
        missing = self.request("GET", "/data/test/no-such-file.sqlite3")
        self.assertEqual(missing[0], 404)
        with mock.patch.object(server, "STATE_DIR", state):
            for url in refused:
                status, _, body = self.request("GET", url, headers={"Range": "bytes=0-5"})
                self.assertEqual(status, 404, url)
                self.assertEqual(body, missing[2], url)  # the same answer as a file that does not exist
                self.assertNotIn(b"secret", body)
            # a companion is only one of the track's own index names
            self.assertEqual(self.request("GET", "/data/test/sample.bed?companion=..%2Fworkspaces.sqlite3")[0], 404)
            # leaving the data root, also percent-encoded
            for url in ("/data/test/../../etc/passwd", "/data/test/%2e%2e/%2e%2e/etc/passwd"):
                self.assertEqual(self.request("GET", url)[0], 403, url)
            # LocusCompare reads only what /data/ serves
            status, _, body = self.request("GET", "/api/locuscompare?track=/data/test/view.bed&chrom=chr1&start=1&end=10")
            self.assertEqual(status, 404, body)
        # active content is never sent as such (an allowed .gz name can hide any type)
        for name in ("x.html.gz", "x.svg.gz", "x.js.gz"):
            (self.root / name).write_bytes(b"<script>alert(1)</script>")
            status, headers, _ = self.request("GET", "/data/test/" + name)
            self.assertEqual((status, headers["Content-Type"]), (200, "application/octet-stream"), name)
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        status, headers, _ = self.request("GET", "/data/test/sample.bed")
        self.assertEqual(status, 200)

    def test_reference_id_strips_only_the_fasta_extension(self):
        for name, expected in (("hg38.fa", "hg38"), ("hg38.fa.gz", "hg38"), ("hg38.fasta", "hg38"), ("hg38.2bit", "hg38"),
                               ("my.fasta.gz", "my"), ("my.fast.fa", "my.fast"), ("GRCh38.p14.genome.fa", "GRCh38.p14.genome"),
                               ("mm10.FA", "mm10"), ("genome", "genome")):
            self.assertEqual(server.reference_id(name), expected, name)
        (self.root / "my.fasta.gz").write_bytes(b"x")
        status, _, body = self.request("GET", "/api/track?root=test&path=my.fasta.gz")
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["reference"]["id"], "my")

    def test_ld_cache_answers_like_a_fresh_calculation(self):
        panel = self.root / "panel"
        panel.mkdir()
        for suffix in (".bed", ".bim", ".fam"):
            (panel / ("chr9" + suffix)).write_bytes(b"x")
        (panel / "chr9.vcf.gz").write_bytes(b"x")
        (panel / "chr9.vcf.gz.tbi").write_bytes(b"x")
        positions = list(range(100010, 149990, 500))
        calls = []

        def plink(command, **kwargs):
            calls.append(command)
            out = command[command.index("--out") + 1]
            Path(out + ".vcor").write_text("#CHROM_A\tPOS_A\tID_A\tCHROM_B\tPOS_B\tID_B\tREF_B\tALT1_B\tUNPHASED_R2\n" + "".join(
                "9\t125000\trsLead\t9\t{0}\trs{0}\tA\tG\t0.5\n".format(position) for position in positions))
            return mock.Mock(returncode=0)

        settings = {"bfileTemplate": str(panel / "chr{chrom}"), "vcfTemplate": str(panel / "chr{chrom}.vcf.gz")}
        reference = {"position": 125000, "id": "rsLead", "ref": "A", "alt": "G"}
        with mock.patch.object(server, "ld_reference_settings", return_value=settings), \
                mock.patch.object(server, "resolve_ld_reference_variant", return_value=reference), \
                mock.patch.object(server.subprocess, "run", side_effect=plink):
            server.LD_CACHE.clear()
            narrow = server.calculate_local_ld("9", 120000, 130000, 125000, "A", "G")
            wide = server.calculate_local_ld("9", 101000, 149000, 125000, "A", "G")  # the same 50 kb window
            self.assertEqual(len(calls), 1)  # the second came from the cache
            server.LD_CACHE.clear()
            fresh = server.calculate_local_ld("9", 101000, 149000, 125000, "A", "G")
            server.LD_CACHE.clear()
        self.assertEqual(wide, fresh)
        self.assertEqual(len(wide["variants"]), len([p for p in positions if 101000 <= p <= 149000]) + 1)  # + the lead
        self.assertEqual(len(narrow["variants"]), len([p for p in positions if 120000 <= p <= 130000]) + 1)
        self.assertEqual((wide["start"], wide["end"]), (101000, 149000))

    def test_a_tool_timeout_is_answered(self):
        def slow(*args, **kwargs):
            raise server.subprocess.TimeoutExpired(["/usr/bin/tabix", "x"], 60)
        with mock.patch.object(server.LOCUSCOMPARE, "compare", side_effect=slow):
            status, _, body = self.request("GET", "/api/locuscompare?track=/data/test/study.hg38.gwas.gz&chrom=chr1&start=1&end=1000")
        self.assertEqual(status, 504, body)
        self.assertIn("tabix did not finish within 60 s", json.loads(body)["error"])

    def test_private_liftover_outputs_never_reach_the_shared_lists(self):
        liftover_dir = self.root / "liftover"
        private = liftover_dir / "private" / "abc123"
        private.mkdir(parents=True)
        (private / "secret.hg38.bed").write_bytes(b"chr1\t1\t2\n")
        relative = "liftover/private/abc123/secret.hg38.bed"
        with mock.patch.object(server, "LIFTOVER_DIR", liftover_dir):
            # loading it does not share it (as before)
            status, _, _ = self.request("GET", "/api/track?root=test&path=" + relative)
            self.assertEqual(status, 200)
            self.assertEqual(self.shared_tracks(), [])
            # nor does a saved view that holds it
            server.SESSION_DIR.mkdir(parents=True, exist_ok=True)
            view = {"tracks": [{"url": "/data/{}/test/{}".format(self.alice_workspace_id, relative)}, {"url": "/data/test/sample.bed"}]}
            (server.SESSION_DIR / "privatelink.json").write_text(json.dumps({"state": view}))
            self.assertEqual(server.seed_shared_tracks(self.workspace_store, self.home_root), 1)
            self.assertEqual([item["path"] for item in self.shared_tracks()], ["sample.bed"])
            # a row that got onto the list before is dropped
            self.workspace_store.seed_shared_track("test", relative, "secret.hg38.bed", "bed", "track", 9, 0, "hg38", None,
                                                   "2026-01-01T00:00:00+00:00")
            self.assertEqual([item["path"] for item in self.shared_tracks()], ["sample.bed"])
            # nor can it join a trackset
            status, _, body = self.post_json("/api/tracksets", {"name": "Leak", "members": [{"root": "test", "path": relative}]})
            self.assertEqual(status, 400, body)
            # converting it again keeps the new file private
            job = {"id": "abcdef123456", "key": "k", "status": "queued", "outputPath": None}
            with mock.patch.object(server.LIFTOVER, "start", return_value=job) as start:
                status, _, body = self.post_json("/api/liftover/files", {"root": "test", "path": relative, "from": "hg38", "to": "hg19"})
                self.assertEqual(status, 202, body)
                self.assertTrue(start.call_args[1]["private"])
                status, _, body = self.post_json("/api/liftover/files", {"root": "test", "path": "sample.bed", "from": "hg38", "to": "hg19"})
                self.assertEqual(status, 202, body)
                self.assertFalse(start.call_args[1]["private"])

    def test_interact_files_are_not_offered_for_liftover(self):
        self.assertEqual(server.liftover_format(Path("loops.hg19.interact"), "bedpe"), "interact")
        self.assertEqual(server.liftover_format(Path("loops.hg19.bigInteract"), "bedpe"), "biginteract")
        self.assertEqual(server.liftover_format(Path("loops.hg19.bedpe"), "bedpe"), "bedpe")
        (self.root / "loops.hg19.interact").write_text("chr1\t10\t500\tx\t1\t2\t.\t0\tchr1\t10\t20\t.\t.\tchr1\t490\t500\t.\t.\n")
        with mock.patch.object(server.LIFTOVER, "chain", return_value=Path("hg19ToHg38.over.chain.gz")):
            status, _, body = self.request("GET", "/api/track?root=test&path=loops.hg19.interact&genome=hg38")
        self.assertEqual(status, 200, body)
        payload = json.loads(body)
        self.assertEqual(payload["track"]["format"], "bedpe")  # still loads as before
        self.assertIn("interact", payload["build"]["liftover"])

    # ------------------------------------------------------------ unread request bodies close the connection

    def raw_exchange(self, data, wait_for_close=True):
        import socket
        connection = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        connection.sendall(data)
        received = b""
        try:
            while True:
                chunk = connection.recv(65536)
                if not chunk:
                    break
                received += chunk
                if not wait_for_close and b"\r\n\r\n" in received:
                    break
        except OSError:
            pass
        connection.close()
        return received

    def test_unread_request_bodies_close_the_connection(self):
        smuggled = b"GET /api/workspaces HTTP/1.1\r\nHost: x\r\n\r\n"
        cookie = self.workspace_cookie.encode()
        requests = [
            b"GET /api/health HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n" % len(smuggled),
            b"HEAD /api/health HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n" % len(smuggled),
            b"DELETE /api/profiles/0123456789abcdef0123 HTTP/1.1\r\nHost: x\r\nCookie: " + cookie
            + b"\r\nContent-Length: %d\r\n\r\n" % len(smuggled),
            b"OPTIONS /api/health HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n" % len(smuggled),
            b"GET /api/health HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n",
            # answered early: cross-site (403), a body too large to read (400), unknown path (404)
            b"POST /api/workspaces/select HTTP/1.1\r\nHost: x\r\nOrigin: http://elsewhere\r\nContent-Length: %d\r\n\r\n" % len(smuggled),
            b"POST /api/sessions HTTP/1.1\r\nHost: x\r\nCookie: " + cookie + b"\r\nContent-Length: 99999999\r\n\r\n",
            b"POST /api/nothing HTTP/1.1\r\nHost: x\r\nCookie: " + cookie + b"\r\nContent-Length: %d\r\n\r\n" % len(smuggled),
        ]
        for request in requests:
            body = b"" if b"chunked" in request or b"99999999" in request else smuggled
            received = self.raw_exchange(request + (b"0\r\n\r\n" + smuggled if b"chunked" in request else body))
            self.assertEqual(received.count(b"HTTP/1.1 "), 1, request)  # the smuggled request is never answered
            self.assertIn(b"\r\nConnection: close\r\n", received, request)

    def test_bodies_that_are_read_keep_the_connection_alive(self):
        cookie = self.workspace_cookie.encode()
        body = json.dumps({"tracks": []}).encode()
        # with "Expect: 100-continue" the server reads the body after its interim answer
        head = (b"POST /api/sessions HTTP/1.1\r\nHost: x\r\nCookie: " + cookie + b"\r\nContent-Type: application/json\r\n"
                b"Expect: 100-continue\r\nContent-Length: %d\r\n\r\n" % len(body))
        import socket
        connection = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        connection.sendall(head)
        interim = connection.recv(65536)
        self.assertTrue(interim.startswith(b"HTTP/1.1 100"), interim)
        self.assertNotIn(b"Connection: close", interim)
        connection.sendall(body + b"GET /api/health HTTP/1.1\r\nHost: x\r\n\r\n")
        received = b""
        while received.count(b"HTTP/1.1 ") < 2:
            chunk = connection.recv(65536)
            if not chunk:
                break
            received += chunk
        connection.close()
        self.assertIn(b"HTTP/1.1 201", received)
        self.assertIn(b"HTTP/1.1 200", received)  # the next request on the same connection
        self.assertNotIn(b"Connection: close", received)


class LocalModeServerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        (self.root / "local.bed").write_bytes(b"chr1\t5\t15\tlocal\n")
        self.previous_local_mode = server.LOCAL_MODE
        self.previous_roots = server.DATA_ROOTS
        self.previous_sessions = server.SESSION_DIR
        self.previous_profiles = server.PROFILE_DIR
        server.LOCAL_MODE = True
        server.DATA_ROOTS = {"local-root": {"path": self.root, "label": "This Mac"}}
        server.SESSION_DIR = self.root / "sessions"
        server.PROFILE_DIR = self.root / "profiles"
        self.workspace_store = WorkspaceStore(self.root / "workspaces.sqlite3")
        self.httpd = server.GenomeCanvasHTTPServer(
            ("127.0.0.1", 0), server.GenomeCanvasHandler, self.workspace_store, self.root / "missing-homes"
        )
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)
        server.LOCAL_MODE = self.previous_local_mode
        server.DATA_ROOTS = self.previous_roots
        server.SESSION_DIR = self.previous_sessions
        server.PROFILE_DIR = self.previous_profiles
        self.temporary.cleanup()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        connection.close()
        return result

    def test_local_mode_auto_selects_one_workspace_and_serves_local_files(self):
        status, _, body = self.request("GET", "/api/workspaces")
        self.assertEqual(status, 200)
        workspaces = json.loads(body)
        self.assertTrue(workspaces["localMode"])
        self.assertEqual(workspaces["selected"], {"id": "local", "name": "This Mac", "kind": "local"})
        self.assertEqual(len(workspaces["workspaces"]), 1)

        status, _, body = self.request("GET", "/api/config")
        self.assertEqual(status, 200)
        config = json.loads(body)
        self.assertTrue(config["localMode"])
        self.assertEqual(config["workspaceKind"], "local")
        self.assertEqual(config["roots"], [{"id": "local-root", "label": "This Mac"}])

        status, _, body = self.request("GET", "/api/track?root=local-root&path=local.bed")
        self.assertEqual(status, 200)
        track = json.loads(body)["track"]
        self.assertEqual(track["url"], "/data/local/local-root/local.bed")
        status, _, body = self.request("GET", track["url"])
        self.assertEqual(status, 200)
        self.assertEqual(body, b"chr1\t5\t15\tlocal\n")

    def test_local_mode_rejects_workspace_creation(self):
        body = json.dumps({"name": "unused"}).encode("utf-8")
        status, _, payload = self.request(
            "POST",
            "/api/workspaces",
            body=body,
            headers={"Content-Type": "application/json", "Content-Length": str(len(body))},
        )
        self.assertEqual(status, 403, payload)


if __name__ == "__main__":
    unittest.main()
