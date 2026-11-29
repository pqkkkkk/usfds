"""M3 acceptance tests for archive-only lifecycle REST API, RBAC, and include_archived filtering (ISS-065)."""
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from usfds_core.domain.entities.dataset import Dataset
from usfds_core.domain.entities.enums import (
	ExecutionType,
	FeatureComputeKind,
	FeatureMegafamily,
	FeatureStatus,
	LogicalDataType,
	ModelVersionStatus,
	RoleScope,
	RuleAction,
	RuleStatus,
	UserStatus,
)
from usfds_core.domain.entities.feature import Feature, FeatureSet
from usfds_core.domain.entities.model import Model, ModelVersion
from usfds_core.domain.entities.rule import Rule
from usfds_core.domain.entities.system import Project, User
from usfds_infra.database.repos.auth import (
	SqlProjectMemberRepository,
	SqlRoleRepository,
	SqlUserRepository,
)
from usfds_infra.database.repos.dataset import SqliteDatasetRepository
from usfds_infra.database.repos.feature import SqlFeatureRepository, SqlFeatureSetRepository
from usfds_infra.database.repos.model import SqliteModelRepository, SqliteModelVersionRepository
from usfds_infra.database.repos.project import SqliteProjectRepository
from usfds_infra.database.repos.rule import SqliteRuleRepository
from usfds_infra.security import PasswordHasher
from usfds_server import dependencies
from usfds_server.api import app


def _login_headers(test_client: TestClient, username: str, password: str) -> dict[str, str]:
	res = test_client.post("/api/v1/auth/login", json={"username": username, "password": password})
	assert res.status_code == 200, res.text
	return {"Authorization": f"Bearer {res.json()['data']['access_token']}"}


def _seed_users_and_project(session):
	hasher = PasswordHasher()
	user_repo = SqlUserRepository(session)
	role_repo = SqlRoleRepository(session)
	member_repo = SqlProjectMemberRepository(session)
	proj_repo = SqliteProjectRepository(session)

	pa = user_repo.save(
		User(
			user_id=uuid4(),
			username="pa_arch",
			email="pa_arch@usfds.local",
			password_hash=hasher.hash("Pass123!"),
			status=UserStatus.ACTIVE,
		)
	)
	ds1 = user_repo.save(
		User(
			user_id=uuid4(),
			username="ds1_arch",
			email="ds1_arch@usfds.local",
			password_hash=hasher.hash("Pass123!"),
			status=UserStatus.ACTIVE,
		)
	)
	ds2 = user_repo.save(
		User(
			user_id=uuid4(),
			username="ds2_arch",
			email="ds2_arch@usfds.local",
			password_hash=hasher.hash("Pass123!"),
			status=UserStatus.ACTIVE,
		)
	)
	fa = user_repo.save(
		User(
			user_id=uuid4(),
			username="fa_arch",
			email="fa_arch@usfds.local",
			password_hash=hasher.hash("Pass123!"),
			status=UserStatus.ACTIVE,
		)
	)
	sys_member = role_repo.get_by_scope_and_name(RoleScope.SYSTEM, "system_member")
	for u in (pa, ds1, ds2, fa):
		role_repo.set_system_user_roles(u.user_id, [sys_member.role_id])

	project = proj_repo.save(Project(project_name="RBAC Archive Project", user_id=pa.user_id))
	pa_role = role_repo.get_by_scope_and_name(RoleScope.PROJECT, "project_admin")
	ds_role = role_repo.get_by_scope_and_name(RoleScope.PROJECT, "data_scientist")
	fa_role = role_repo.get_by_scope_and_name(RoleScope.PROJECT, "fraud_analyst")

	member_repo.add_member(project.project_id, pa.user_id, pa_role.role_id, added_by=pa.user_id)
	member_repo.add_member(project.project_id, ds1.user_id, ds_role.role_id, added_by=pa.user_id)
	member_repo.add_member(project.project_id, ds2.user_id, ds_role.role_id, added_by=pa.user_id)
	member_repo.add_member(project.project_id, fa.user_id, fa_role.role_id, added_by=pa.user_id)
	session.flush()
	return project, pa, ds1, ds2, fa


def _seed_lineage_resources(session, project_id: UUID, owner_id: UUID, suffix: str):
	ds_repo = SqliteDatasetRepository(session)
	rule_repo = SqliteRuleRepository(session)
	feat_repo = SqlFeatureRepository(session)
	fset_repo = SqlFeatureSetRepository(session)
	model_repo = SqliteModelRepository(session)
	ver_repo = SqliteModelVersionRepository(session)

	dataset = ds_repo.save(
		Dataset(dataset_name=f"ds_{suffix}", user_id=owner_id, project_id=project_id)
	)
	rule = rule_repo.save(
		Rule(
			project_id=project_id,
			user_id=owner_id,
			rule_code=f"R_{suffix.upper()}",
			name=f"Rule {suffix}",
			description="test",
			status=RuleStatus.INACTIVE,
		)
	)
	feature = feat_repo.save(
		Feature(
			project_id=project_id,
			user_id=owner_id,
			feature_key=f"feat_{suffix}",
			display_name=f"Feature {suffix}",
			megafamily=FeatureMegafamily.MONETARY,
			compute_kind=FeatureComputeKind.EXPRESSION,
			output_type=LogicalDataType.NUMERIC,
			config_json={"expr": "amount * 2"},
			required_inputs=["amount"],
			status=FeatureStatus.DRAFT,
		)
	)
	feature_set = fset_repo.save(
		FeatureSet(
			project_id=project_id,
			user_id=owner_id,
			set_key=f"fset_{suffix}",
			name=f"Set {suffix}",
			feature_ids=[],
		)
	)
	model = model_repo.save(
		Model(
			model_name=f"model_{suffix}",
			project_id=project_id,
			user_id=owner_id,
			execution_type=ExecutionType.SCRIPT,
		)
	)
	version = ver_repo.save(
		ModelVersion(
			model_id=model.model_id,
			project_id=project_id,
			user_id=owner_id,
			semver="v1",
			artifact_uri=f"models/{model.model_id}/v1/model.joblib",
			status=ModelVersionStatus.CANDIDATE,
		)
	)
	session.flush()
	return {
		"dataset": dataset,
		"rule": rule,
		"feature": feature,
		"feature_set": feature_set,
		"model": model,
		"version": version,
	}


def test_legacy_lineage_delete_routes_removed_and_non_lineage_deletes_kept(client):
	"""ISS-065: The 5 lineage DELETE routes are removed (404/405), while member & system-metadata DELETE routes remain."""
	dummy_id = uuid4()
	for path in (
		f"/api/v1/projects/{dummy_id}",
		f"/api/v1/datasets/{dummy_id}",
		f"/api/v1/rules/{dummy_id}",
		f"/api/v1/features/{dummy_id}?project_id={dummy_id}",
		f"/api/v1/feature-sets/{dummy_id}?project_id={dummy_id}",
	):
		res = client.delete(path)
		assert res.status_code in (404, 405), f"Expected 404/405 for removed DELETE {path}, got {res.status_code}"

	# Non-lineage DELETE routes are still registered in the OpenAPI/route table
	registered_deletes = {
		route.path
		for route in app.routes
		if hasattr(route, "methods") and "DELETE" in (route.methods or ())
	}
	assert "/api/v1/projects/{project_id}/members/{user_id}" in registered_deletes
	assert "/api/v1/projects/{project_id}/members/{user_id}/roles/{role_id}" in registered_deletes
	assert "/api/v1/system-metadata/columns/{metadata_id}" in registered_deletes
	assert "/api/v1/projects/{project_id}" not in registered_deletes
	assert "/api/v1/datasets/{dataset_id}" not in registered_deletes
	assert "/api/v1/rules/{rule_id}" not in registered_deletes
	assert "/api/v1/features/{feature_id}" not in registered_deletes
	assert "/api/v1/feature-sets/{feature_set_id}" not in registered_deletes


def test_archive_and_unarchive_endpoints_enforce_rbac_project_and_own_scope(server_settings, monkeypatch):
	"""ISS-065 / INV-001..003: All 14 archive/unarchive endpoints enforce project_admin (PROJECT), data_scientist (OWN), and fraud_analyst (403)."""
	monkeypatch.setattr(server_settings, "auth_mode", "required")
	monkeypatch.setattr(server_settings, "bootstrap_admin_username", "admin")
	monkeypatch.setattr(server_settings, "bootstrap_admin_password", "AdminPass123!")

	with TestClient(app) as test_client:
		with dependencies._session_factory() as session:
			project, pa, ds1, ds2, fa = _seed_users_and_project(session)
			ds1_res = _seed_lineage_resources(session, project.project_id, ds1.user_id, "ds1")
			ds2_res = _seed_lineage_resources(session, project.project_id, ds2.user_id, "ds2")
			session.commit()

		pa_h = _login_headers(test_client, "pa_arch", "Pass123!")
		ds1_h = _login_headers(test_client, "ds1_arch", "Pass123!")
		ds2_h = _login_headers(test_client, "ds2_arch", "Pass123!")
		fa_h = _login_headers(test_client, "fa_arch", "Pass123!")
		pid = project.project_id

		def _endpoints_for(res_map):
			return [
				(f"/api/v1/datasets/{res_map['dataset'].dataset_id}/archive?project_id={pid}", f"/api/v1/datasets/{res_map['dataset'].dataset_id}/unarchive?project_id={pid}"),
				(f"/api/v1/rules/{res_map['rule'].rule_id}/archive?project_id={pid}", f"/api/v1/rules/{res_map['rule'].rule_id}/unarchive?project_id={pid}"),
				(f"/api/v1/features/{res_map['feature'].feature_id}/archive?project_id={pid}", f"/api/v1/features/{res_map['feature'].feature_id}/unarchive?project_id={pid}"),
				(f"/api/v1/feature-sets/{res_map['feature_set'].feature_set_id}/archive?project_id={pid}", f"/api/v1/feature-sets/{res_map['feature_set'].feature_set_id}/unarchive?project_id={pid}"),
				(f"/api/v1/training/models/{res_map['model'].model_id}/versions/{res_map['version'].version_id}/archive?project_id={pid}", f"/api/v1/training/models/{res_map['model'].model_id}/versions/{res_map['version'].version_id}/unarchive?project_id={pid}"),
				(f"/api/v1/training/models/{res_map['model'].model_id}/archive?project_id={pid}", f"/api/v1/training/models/{res_map['model'].model_id}/unarchive?project_id={pid}"),
			]

		# 1. fraud_analyst receives 403 on all 7 resources
		assert test_client.post(f"/api/v1/projects/{pid}/archive", headers=fa_h).status_code == 403
		for arch_url, unarch_url in _endpoints_for(ds1_res):
			assert test_client.post(arch_url, headers=fa_h).status_code == 403, arch_url
			assert test_client.post(unarch_url, headers=fa_h).status_code == 403, unarch_url

		# 2. data_scientist (ds1) gets 403 on project archive and on ds2's resources (OWN scope)
		assert test_client.post(f"/api/v1/projects/{pid}/archive", headers=ds1_h).status_code == 403
		for arch_url, _ in _endpoints_for(ds2_res):
			assert test_client.post(arch_url, headers=ds1_h).status_code == 403, f"ds1 should not archive ds2: {arch_url}"

		# 3. data_scientist (ds1) succeeds archiving & unarchiving OWN resources
		for arch_url, unarch_url in _endpoints_for(ds1_res):
			r_arch = test_client.post(arch_url, headers=ds1_h)
			assert r_arch.status_code == 200, f"{arch_url}: {r_arch.text}"
			assert r_arch.json()["data"]["status"] == "ARCHIVED"
			assert r_arch.json()["data"]["archived_at"] is not None

			# Second archive -> 409 Conflict
			assert test_client.post(arch_url, headers=ds1_h).status_code == 409

			# ds2 cannot unarchive ds1's resource
			assert test_client.post(unarch_url, headers=ds2_h).status_code == 403

			r_unarch = test_client.post(unarch_url, headers=ds1_h)
			assert r_unarch.status_code == 200, f"{unarch_url}: {r_unarch.text}"
			assert r_unarch.json()["data"]["status"] != "ARCHIVED"
			assert r_unarch.json()["data"]["archived_at"] is None

		# 4. project_admin (pa) succeeds on peer resources (ds2) AND project archive/unarchive
		for arch_url, unarch_url in _endpoints_for(ds2_res):
			assert test_client.post(arch_url, headers=pa_h).status_code == 200, arch_url
			assert test_client.post(unarch_url, headers=pa_h).status_code == 200, unarch_url

		r_proj_arch = test_client.post(f"/api/v1/projects/{pid}/archive", headers=pa_h)
		assert r_proj_arch.status_code == 200, r_proj_arch.text
		assert r_proj_arch.json()["data"]["status"] == "ARCHIVED"
		assert r_proj_arch.json()["data"]["archived_at"] is not None

		# Unarchive project
		r_proj_unarch = test_client.post(f"/api/v1/projects/{pid}/unarchive", headers=pa_h)
		assert r_proj_unarch.status_code == 200, r_proj_unarch.text
		assert r_proj_unarch.json()["data"]["status"] == "ACTIVE"
		assert r_proj_unarch.json()["data"]["archived_at"] is None


def test_list_endpoints_default_hide_archived_and_respect_include_archived_param(client, server_session_factory):
	"""ISS-065: All 7 GET list endpoints hide ARCHIVED records by default and return them when include_archived=true."""
	me = client.get("/api/v1/auth/me").json()["data"]
	admin_id = UUID(me["user_id"])

	with server_session_factory() as session:
		proj_repo = SqliteProjectRepository(session)
		p_active = proj_repo.save(Project(project_name="List Active Proj", user_id=admin_id))
		p_arch = proj_repo.save(Project(project_name="List Arch Proj", user_id=admin_id))
		r_active = _seed_lineage_resources(session, p_active.project_id, admin_id, "act")
		r_arch = _seed_lineage_resources(session, p_active.project_id, admin_id, "arc")
		# Extra model version on r_active's model to test model_versions list
		ver_repo = SqliteModelVersionRepository(session)
		v_arch = ver_repo.save(
			ModelVersion(
				model_id=r_active["model"].model_id,
				project_id=p_active.project_id,
				user_id=admin_id,
				semver="v2",
				artifact_uri=f"models/{r_active['model'].model_id}/v2/model.joblib",
				status=ModelVersionStatus.CANDIDATE,
			)
		)
		session.commit()

	pid = p_active.project_id
	# Archive one of each of the 7 resources via REST API
	assert client.post(f"/api/v1/projects/{p_arch.project_id}/archive").status_code == 200
	assert client.post(f"/api/v1/datasets/{r_arch['dataset'].dataset_id}/archive?project_id={pid}").status_code == 200
	assert client.post(f"/api/v1/rules/{r_arch['rule'].rule_id}/archive?project_id={pid}").status_code == 200
	assert client.post(f"/api/v1/features/{r_arch['feature'].feature_id}/archive?project_id={pid}").status_code == 200
	assert client.post(f"/api/v1/feature-sets/{r_arch['feature_set'].feature_set_id}/archive?project_id={pid}").status_code == 200
	assert client.post(f"/api/v1/training/models/{r_arch['model'].model_id}/archive?project_id={pid}").status_code == 200
	assert client.post(f"/api/v1/training/models/{r_active['model'].model_id}/versions/{v_arch.version_id}/archive?project_id={pid}").status_code == 200

	checks = [
		("/api/v1/projects", "project_id", str(p_active.project_id), str(p_arch.project_id)),
		(f"/api/v1/datasets?project_id={pid}", "dataset_id", str(r_active["dataset"].dataset_id), str(r_arch["dataset"].dataset_id)),
		(f"/api/v1/rules?project_id={pid}", "rule_id", str(r_active["rule"].rule_id), str(r_arch["rule"].rule_id)),
		(f"/api/v1/features?project_id={pid}&include_builtin=false", "feature_id", str(r_active["feature"].feature_id), str(r_arch["feature"].feature_id)),
		(f"/api/v1/feature-sets?project_id={pid}&include_builtin=false", "feature_set_id", str(r_active["feature_set"].feature_set_id), str(r_arch["feature_set"].feature_set_id)),
		(f"/api/v1/training/models?project_id={pid}", "model_id", str(r_active["model"].model_id), str(r_arch["model"].model_id)),
		(f"/api/v1/training/models/{r_active['model'].model_id}/versions?project_id={pid}", "version_id", str(r_active["version"].version_id), str(v_arch.version_id)),
	]

	for url, id_field, active_id, archived_id in checks:
		sep = "&" if "?" in url else "?"
		default_items = client.get(url).json()["data"]["items"]
		default_ids = {item[id_field] for item in default_items}
		assert active_id in default_ids, f"Active missing in {url}"
		assert archived_id not in default_ids, f"Archived leaked in default {url}"

		all_items = client.get(f"{url}{sep}include_archived=true").json()["data"]["items"]
		all_ids = {item[id_field] for item in all_items}
		assert active_id in all_ids and archived_id in all_ids, f"include_archived=true missing items in {url}"


def test_archive_unarchive_endpoints_prevent_cross_project_existence_oracle(server_settings, monkeypatch):
	"""INV-002: Archive/unarchive routes authorize project_id BEFORE fetching records (no 403-vs-404 existence oracle)."""
	monkeypatch.setattr(server_settings, "auth_mode", "required")
	monkeypatch.setattr(server_settings, "bootstrap_admin_username", "admin")
	monkeypatch.setattr(server_settings, "bootstrap_admin_password", "AdminPass123!")

	with TestClient(app) as test_client:
		with dependencies._session_factory() as session:
			proj_a, pa_a, _, _, _ = _seed_users_and_project(session)
			hasher = PasswordHasher()
			user_repo = SqlUserRepository(session)
			role_repo = SqlRoleRepository(session)
			member_repo = SqlProjectMemberRepository(session)
			proj_repo = SqliteProjectRepository(session)

			pa_b = user_repo.save(
				User(
					user_id=uuid4(),
					username="pa_b_oracle",
					email="pa_b_oracle@usfds.local",
					password_hash=hasher.hash("Pass123!"),
					status=UserStatus.ACTIVE,
				)
			)
			sys_member = role_repo.get_by_scope_and_name(RoleScope.SYSTEM, "system_member")
			role_repo.set_system_user_roles(pa_b.user_id, [sys_member.role_id])
			proj_b = proj_repo.save(Project(project_name="Oracle Project B", user_id=pa_b.user_id))
			pa_role = role_repo.get_by_scope_and_name(RoleScope.PROJECT, "project_admin")
			member_repo.add_member(proj_b.project_id, pa_b.user_id, pa_role.role_id, added_by=pa_b.user_id)
			res_b = _seed_lineage_resources(session, proj_b.project_id, pa_b.user_id, "oracle_b")
			session.commit()

		pa_a_h = _login_headers(test_client, "pa_arch", "Pass123!")
		pid_a = proj_a.project_id
		pid_b = proj_b.project_id
		missing_id = uuid4()

		probe_pairs = [
			(
				f"/api/v1/datasets/{res_b['dataset'].dataset_id}/archive",
				f"/api/v1/datasets/{missing_id}/archive",
			),
			(
				f"/api/v1/rules/{res_b['rule'].rule_id}/archive",
				f"/api/v1/rules/{missing_id}/archive",
			),
			(
				f"/api/v1/features/{res_b['feature'].feature_id}/archive",
				f"/api/v1/features/{missing_id}/archive",
			),
			(
				f"/api/v1/feature-sets/{res_b['feature_set'].feature_set_id}/archive",
				f"/api/v1/feature-sets/{missing_id}/archive",
			),
			(
				f"/api/v1/training/models/{res_b['model'].model_id}/archive",
				f"/api/v1/training/models/{missing_id}/archive",
			),
			(
				f"/api/v1/training/models/{res_b['model'].model_id}/versions/{res_b['version'].version_id}/archive",
				f"/api/v1/training/models/{res_b['model'].model_id}/versions/{missing_id}/archive",
			),
		]

		for existing_b_path, missing_path in probe_pairs:
			# 1. Authorized project_id=proj_a: both Project B's real ID and a random ID return identical 404
			assert test_client.post(existing_b_path, params={"project_id": str(pid_a)}, headers=pa_a_h).status_code == 404
			assert test_client.post(missing_path, params={"project_id": str(pid_a)}, headers=pa_a_h).status_code == 404

			# 2. Unauthorized project_id=proj_b: both return identical 403 before DB lookup
			assert test_client.post(existing_b_path, params={"project_id": str(pid_b)}, headers=pa_a_h).status_code == 403
			assert test_client.post(missing_path, params={"project_id": str(pid_b)}, headers=pa_a_h).status_code == 403

		# 3. Omitting project_id on /models/{id}/archive without model_builtin:manage -> identical 403 (no oracle)
		assert test_client.post(f"/api/v1/training/models/{res_b['model'].model_id}/archive", headers=pa_a_h).status_code == 403
		assert test_client.post(f"/api/v1/training/models/{missing_id}/archive", headers=pa_a_h).status_code == 403
