"""Engine-agnostic Fraud Network Graph Link Analysis domain service (ISS-041 / ISS-066 / SUC-19)."""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence
from uuid import UUID

from usfds_core.domain.entities.detection import DetectionJob
from usfds_core.services.investigation.graph_ports import (
	GraphEdgeRecord,
	GraphEngineUnavailableError,
	GraphQueryContext,
	GraphSecondaryRecord,
	GraphUserRecord,
	IGraphEngineProvider,
	IGraphFactSource,
	MISSING_ENTITY_MESSAGE,
	SECONDARY_ENTITY_SPECS,
	SUPPORTED_ENTITY_TYPES,
	make_node_id,
	split_node_id,
)

MAX_EXPAND_NEIGHBORS = 50
MAX_CANVAS_NODES = 200
DEFAULT_SUPER_NODE_DEGREE = 50


@dataclass
class LiveRiskOverlay:
	"""Live Case and Blacklist risk signals overlaid on graph queries."""

	blacklisted: set[tuple[str, str]] = field(default_factory=set)
	open_case_counts: dict[str, int] = field(default_factory=dict)
	resolved_fraud_counts: dict[str, int] = field(default_factory=dict)
	user_case_ids: dict[str, list[str]] = field(default_factory=dict)
	event_case_ids: dict[str, str] = field(default_factory=dict)


class INetworkGraphService(ABC):
	"""Port for fraud network link analysis and edge inspection."""

	@abstractmethod
	def list_hubs(
		self,
		project_id: UUID,
		jobs: Sequence[DetectionJob],
		overlay: Optional[LiveRiskOverlay] = None,
		days: int = 90,
		limit: int = 20,
		artifact_path: Optional[str] = None,
	) -> dict[str, Any]:
		raise NotImplementedError

	@abstractmethod
	def get_subgraph(
		self,
		project_id: UUID,
		jobs: Sequence[DetectionJob],
		seed_type: str,
		seed_value: str,
		overlay: Optional[LiveRiskOverlay] = None,
		hops: int = 2,
		days: int = 90,
		entity_types: Optional[Sequence[str]] = None,
		hide_super_nodes: bool = False,
		artifact_path: Optional[str] = None,
	) -> dict[str, Any]:
		raise NotImplementedError

	@abstractmethod
	def expand_node(
		self,
		project_id: UUID,
		jobs: Sequence[DetectionJob],
		entity_type: str,
		entity_value: str,
		existing_node_ids: Sequence[str],
		overlay: Optional[LiveRiskOverlay] = None,
		days: int = 90,
		entity_types: Optional[Sequence[str]] = None,
		hide_super_nodes: bool = False,
		artifact_path: Optional[str] = None,
	) -> dict[str, Any]:
		raise NotImplementedError

	@abstractmethod
	def get_edge_transactions(
		self,
		project_id: UUID,
		jobs: Sequence[DetectionJob],
		user_id: str,
		entity_type: str,
		entity_value: str,
		overlay: Optional[LiveRiskOverlay] = None,
		days: int = 90,
		limit: int = 100,
		artifact_path: Optional[str] = None,
	) -> dict[str, Any]:
		raise NotImplementedError


class NetworkGraphService(INetworkGraphService):
	"""Engine-agnostic fraud link analysis service delegating storage/traversal to IGraphEngineProvider."""

	def __init__(
		self,
		engine: IGraphEngineProvider,
		fact_source: IGraphFactSource,
		super_node_degree_threshold: int = DEFAULT_SUPER_NODE_DEGREE,
	):
		self.engine = engine
		self.fact_source = fact_source
		self.super_node_degree_threshold = max(1, int(super_node_degree_threshold))

	@staticmethod
	def _validate_entity_type(entity_type: str, secondary_only: bool = False) -> str:
		normalized = entity_type.strip().upper()
		allowed = tuple(SECONDARY_ENTITY_SPECS) if secondary_only else SUPPORTED_ENTITY_TYPES
		if normalized not in allowed:
			raise ValueError(f"Unsupported entity type: {entity_type}")
		return normalized

	@staticmethod
	def _normalize_secondary_filter(entity_types: Optional[Sequence[str]]) -> list[str]:
		if not entity_types:
			return list(SECONDARY_ENTITY_SPECS)
		selected = [et.strip().upper() for et in entity_types if et.strip().upper() in SECONDARY_ENTITY_SPECS]
		return list(dict.fromkeys(selected))

	def _ensure_engine_available(self) -> None:
		ok, reason = self.engine.is_available()
		if not ok:
			raise GraphEngineUnavailableError(
				reason or f"Graph engine '{self.engine.engine_id}' is currently unavailable."
			)

	def _build_node_dict(
		self,
		entity_type: str,
		entity_value: str,
		*,
		tx_count: int,
		flagged_tx_count: int,
		total_amount: float = 0.0,
		max_model_score: float = 0.0,
		distinct_users: int = 0,
		merchant_category: Optional[str] = None,
		is_seed: bool = False,
		overlay: LiveRiskOverlay,
	) -> dict[str, Any]:
		is_blacklisted = (entity_type, entity_value) in overlay.blacklisted
		open_cases = overlay.open_case_counts.get(entity_value, 0) if entity_type == "USER_ID" else 0
		resolved_fraud = overlay.resolved_fraud_counts.get(entity_value, 0) if entity_type == "USER_ID" else 0
		case_ids = list(overlay.user_case_ids.get(entity_value, [])) if entity_type == "USER_ID" else []

		if is_blacklisted or resolved_fraud > 0:
			risk_status = "CRITICAL"
		elif open_cases > 0 or flagged_tx_count > 0:
			risk_status = "WARNING"
		else:
			risk_status = "NORMAL"

		is_super = entity_type != "USER_ID" and distinct_users > self.super_node_degree_threshold
		return {
			"id": make_node_id(entity_type, entity_value),
			"entity_type": entity_type,
			"entity_value": entity_value,
			"label": entity_value,
			"tx_count": int(tx_count),
			"flagged_tx_count": int(flagged_tx_count),
			"total_amount": float(total_amount),
			"max_model_score": float(max_model_score),
			"distinct_users": int(distinct_users),
			"merchant_category": merchant_category or None,
			"risk_status": risk_status,
			"is_blacklisted": is_blacklisted,
			"open_case_count": open_cases,
			"resolved_fraud_count": resolved_fraud,
			"case_ids": case_ids,
			"is_super_node": is_super,
			"is_seed": is_seed,
			"pattern_tags": [],
		}

	def _user_record_to_dict(
		self,
		record: GraphUserRecord,
		overlay: LiveRiskOverlay,
		is_seed: bool = False,
	) -> dict[str, Any]:
		return self._build_node_dict(
			"USER_ID",
			record.id,
			tx_count=record.tx_count,
			flagged_tx_count=record.flagged_tx_count,
			total_amount=record.total_amount,
			max_model_score=record.max_model_score,
			is_seed=is_seed,
			overlay=overlay,
		)

	def _secondary_record_to_dict(
		self,
		record: GraphSecondaryRecord,
		overlay: LiveRiskOverlay,
		is_seed: bool = False,
	) -> dict[str, Any]:
		return self._build_node_dict(
			record.entity_type,
			record.id,
			tx_count=record.tx_count,
			flagged_tx_count=record.flagged_tx_count,
			max_model_score=record.max_model_score,
			distinct_users=record.distinct_users,
			merchant_category=record.merchant_category,
			is_seed=is_seed,
			overlay=overlay,
		)

	@staticmethod
	def _edge_record_to_dict(edge: GraphEdgeRecord) -> dict[str, Any]:
		source = make_node_id("USER_ID", edge.user_id)
		target = make_node_id(edge.entity_type, edge.entity_value)
		return {
			"id": f"{source}->{target}",
			"source": source,
			"target": target,
			"rel_type": edge.rel_type,
			"entity_type": edge.entity_type,
			"entity_value": edge.entity_value,
			"user_id": edge.user_id,
			"tx_count": int(edge.tx_count),
			"flagged_tx_count": int(edge.flagged_tx_count),
			"total_amount": float(edge.total_amount),
			"max_model_score": float(edge.max_model_score),
			"first_tx_at": edge.first_tx_at,
			"last_tx_at": edge.last_tx_at,
		}

	@staticmethod
	def _rank_sort_key(node: dict[str, Any]) -> tuple[Any, ...]:
		return (
			0 if node["risk_status"] == "CRITICAL" else 1,
			0 if node["open_case_count"] > 0 else 1,
			-int(node["flagged_tx_count"]),
			-float(node["max_model_score"]),
			-int(node["tx_count"]),
			str(node["id"]),
		)

	def _detect_patterns(
		self,
		ctx: GraphQueryContext,
		nodes_by_id: dict[str, dict[str, Any]],
		overlay: LiveRiskOverlay,
	) -> list[dict[str, Any]]:
		"""Detect DEVICE_IP_CARD_HUB and MERCHANT_RING patterns on secondary nodes."""
		patterns: list[dict[str, Any]] = []
		secondary_nodes = [n for n in nodes_by_id.values() if n["entity_type"] != "USER_ID"]
		for sec_node in secondary_nodes:
			etype = sec_node["entity_type"]
			evalue = sec_node["entity_value"]
			user_risks = self.engine.query_secondary_users_risk(ctx, etype, evalue)
			distinct_users = int(sec_node["distinct_users"])
			flagged_user_ids: list[str] = []
			for ur in user_risks:
				uid_str = str(ur.user_id)
				is_risky_user = (
					int(ur.user_flagged_tx_count) > 0
					or int(ur.edge_flagged_tx_count) > 0
					or ("USER_ID", uid_str) in overlay.blacklisted
					or overlay.open_case_counts.get(uid_str, 0) > 0
					or overlay.resolved_fraud_counts.get(uid_str, 0) > 0
				)
				if is_risky_user:
					flagged_user_ids.append(uid_str)
			flagged_users = len(flagged_user_ids)
			tx_count = max(1, int(sec_node["tx_count"]))
			flagged_tx_count = int(sec_node["flagged_tx_count"])
			flagged_rate = round(flagged_tx_count / tx_count, 4)

			pattern_type: Optional[str] = None
			if etype in ("DEVICE_ID", "IP_ADDRESS", "CARD_ID"):
				if (distinct_users >= 2 and flagged_users >= 1) or (
					distinct_users >= 3 and float(sec_node["max_model_score"]) >= 0.7
				):
					pattern_type = "DEVICE_IP_CARD_HUB"
			elif etype == "MERCHANT_ID":
				if flagged_users >= 3 or (flagged_tx_count >= 3 and flagged_rate >= 0.30):
					pattern_type = "MERCHANT_RING"

			if pattern_type:
				if pattern_type not in sec_node["pattern_tags"]:
					sec_node["pattern_tags"].append(pattern_type)
				involved = [sec_node["id"]] + [
					make_node_id("USER_ID", uid_str)
					for uid_str in flagged_user_ids
					if make_node_id("USER_ID", uid_str) in nodes_by_id
				]
				summary = (
					f"Cụm chia sẻ {etype}: {distinct_users} tài khoản liên kết ({flagged_users} tài khoản rủi ro)"
					if pattern_type == "DEVICE_IP_CARD_HUB"
					else f"Vòng thông đồng Merchant: {flagged_users} tài khoản gắn cờ ({flagged_tx_count}/{sec_node['tx_count']} GD nghi vấn)"
				)
				patterns.append({
					"pattern_type": pattern_type,
					"node_id": sec_node["id"],
					"entity_type": etype,
					"entity_value": evalue,
					"distinct_users": distinct_users,
					"flagged_users": flagged_users,
					"tx_count": int(sec_node["tx_count"]),
					"flagged_tx_count": flagged_tx_count,
					"flagged_rate": flagged_rate,
					"summary": summary,
					"involved_node_ids": involved,
				})
		patterns.sort(key=lambda p: (-p["flagged_users"], -p["flagged_tx_count"], -p["distinct_users"], p["node_id"]))
		return patterns

	def list_hubs(
		self,
		project_id: UUID,
		jobs: Sequence[DetectionJob],
		overlay: Optional[LiveRiskOverlay] = None,
		days: int = 90,
		limit: int = 20,
		artifact_path: Optional[str] = None,
	) -> dict[str, Any]:
		self._ensure_engine_available()
		overlay = overlay or LiveRiskOverlay()
		ctx = GraphQueryContext(project_id=project_id, jobs=tuple(jobs), days=days, artifact_path=artifact_path)
		snapshot = self.engine.prepare_query(ctx)
		if not snapshot.available:
			return {
				"available": False,
				"message": snapshot.message,
				"days": days,
				"hubs": [],
				"total_nodes": 0,
				"total_edges": 0,
			}

		candidates = self.engine.query_hub_candidates(ctx, limit=max(1, int(limit)))
		hubs: list[dict[str, Any]] = []
		for candidate in candidates:
			node = self._secondary_record_to_dict(candidate, overlay)
			user_risks = self.engine.query_secondary_users_risk(ctx, candidate.entity_type, candidate.id)
			flagged_users = sum(
				1
				for ur in user_risks
				if int(ur.user_flagged_tx_count) > 0
				or int(ur.edge_flagged_tx_count) > 0
				or ("USER_ID", str(ur.user_id)) in overlay.blacklisted
				or overlay.open_case_counts.get(str(ur.user_id), 0) > 0
				or overlay.resolved_fraud_counts.get(str(ur.user_id), 0) > 0
			)
			flagged_rate = node["flagged_tx_count"] / max(1, node["tx_count"])
			pattern_type: Optional[str] = None
			if candidate.entity_type in ("DEVICE_ID", "IP_ADDRESS", "CARD_ID") and (
				(node["distinct_users"] >= 2 and flagged_users >= 1)
				or (node["distinct_users"] >= 3 and node["max_model_score"] >= 0.7)
			):
				pattern_type = "DEVICE_IP_CARD_HUB"
			elif candidate.entity_type == "MERCHANT_ID" and (
				flagged_users >= 3 or (node["flagged_tx_count"] >= 3 and flagged_rate >= 0.30)
			):
				pattern_type = "MERCHANT_RING"

			hubs.append({
				"id": node["id"],
				"entity_type": candidate.entity_type,
				"entity_value": node["entity_value"],
				"label": node["label"],
				"distinct_users": node["distinct_users"],
				"tx_count": node["tx_count"],
				"flagged_tx_count": node["flagged_tx_count"],
				"flagged_users": flagged_users,
				"max_model_score": node["max_model_score"],
				"risk_status": node["risk_status"],
				"is_blacklisted": node["is_blacklisted"],
				"is_super_node": node["is_super_node"],
				"pattern_type": pattern_type,
				"merchant_category": node["merchant_category"],
			})

		hubs.sort(
			key=lambda h: (
				0 if h["pattern_type"] is not None else 1,
				0 if h["risk_status"] == "CRITICAL" else 1,
				-int(h["flagged_users"]),
				-int(h["flagged_tx_count"]),
				-int(h["distinct_users"]),
				-float(h["max_model_score"]),
				str(h["id"]),
			)
		)
		return {
			"available": True,
			"message": None,
			"days": days,
			"hubs": hubs[: max(1, int(limit))],
			"total_nodes": snapshot.total_nodes,
			"total_edges": snapshot.total_edges,
		}

	def _query_1hop_from_user_dicts(
		self,
		ctx: GraphQueryContext,
		user_id: str,
		allowed_secondary: Sequence[str],
		hide_super_nodes: bool,
		overlay: LiveRiskOverlay,
	) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
		sec_records, edge_records = self.engine.query_1hop_from_user(ctx, user_id, allowed_secondary)
		nodes: list[dict[str, Any]] = []
		allowed_ids: set[str] = set()
		for rec in sec_records:
			sec_node = self._secondary_record_to_dict(rec, overlay)
			if hide_super_nodes and sec_node["is_super_node"]:
				continue
			nodes.append(sec_node)
			allowed_ids.add(sec_node["id"])
		edges = [
			self._edge_record_to_dict(edge)
			for edge in edge_records
			if make_node_id(edge.entity_type, edge.entity_value) in allowed_ids
		]
		return nodes, edges

	def _query_1hop_from_secondary_dicts(
		self,
		ctx: GraphQueryContext,
		entity_type: str,
		entity_value: str,
		overlay: LiveRiskOverlay,
	) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
		user_records, edge_records = self.engine.query_1hop_from_secondary(ctx, entity_type, entity_value)
		nodes = [self._user_record_to_dict(rec, overlay) for rec in user_records]
		edges = [self._edge_record_to_dict(edge) for edge in edge_records]
		return nodes, edges

	def _fetch_node_dict(
		self,
		ctx: GraphQueryContext,
		entity_type: str,
		entity_value: str,
		overlay: LiveRiskOverlay,
		is_seed: bool = False,
	) -> Optional[dict[str, Any]]:
		rec = self.engine.query_node(ctx, entity_type, entity_value)
		if rec is None:
			return None
		if isinstance(rec, GraphUserRecord):
			return self._user_record_to_dict(rec, overlay, is_seed=is_seed)
		return self._secondary_record_to_dict(rec, overlay, is_seed=is_seed)

	def get_subgraph(
		self,
		project_id: UUID,
		jobs: Sequence[DetectionJob],
		seed_type: str,
		seed_value: str,
		overlay: Optional[LiveRiskOverlay] = None,
		hops: int = 2,
		days: int = 90,
		entity_types: Optional[Sequence[str]] = None,
		hide_super_nodes: bool = False,
		artifact_path: Optional[str] = None,
	) -> dict[str, Any]:
		seed_type = self._validate_entity_type(seed_type)
		seed_value = seed_value.strip()
		if not seed_value:
			raise ValueError("seed_value is required")
		if hops not in (1, 2):
			raise ValueError("hops must be 1 or 2")

		self._ensure_engine_available()
		overlay = overlay or LiveRiskOverlay()
		seed_node_id = make_node_id(seed_type, seed_value)
		ctx = GraphQueryContext(project_id=project_id, jobs=tuple(jobs), days=days, artifact_path=artifact_path)
		snapshot = self.engine.prepare_query(ctx)
		if not snapshot.available:
			return {
				"available": False,
				"message": snapshot.message,
				"seed_node_id": seed_node_id,
				"hops": hops,
				"days": days,
				"nodes": [],
				"edges": [],
				"patterns": [],
				"stats": {"node_count": 0, "edge_count": 0, "pattern_count": 0, "flagged_node_count": 0},
				"truncated_neighbors": False,
				"total_neighbors": 0,
				"canvas_limit_reached": False,
				"notice": snapshot.message,
			}

		allowed_secondary = self._normalize_secondary_filter(entity_types)
		seed_node = self._fetch_node_dict(ctx, seed_type, seed_value, overlay, is_seed=True)
		if seed_node is None:
			return {
				"available": True,
				"message": None,
				"seed_node_id": seed_node_id,
				"hops": hops,
				"days": days,
				"nodes": [],
				"edges": [],
				"patterns": [],
				"stats": {"node_count": 0, "edge_count": 0, "pattern_count": 0, "flagged_node_count": 0},
				"truncated_neighbors": False,
				"total_neighbors": 0,
				"canvas_limit_reached": False,
				"notice": f"Không tìm thấy thực thể hạt giống '{seed_value}' trong cửa sổ {days} ngày.",
			}

		nodes_by_id: dict[str, dict[str, Any]] = {seed_node_id: seed_node}
		edges_by_id: dict[str, dict[str, Any]] = {}
		truncated_neighbors = False
		total_neighbors = 0
		canvas_limit_reached = False

		if seed_type == "USER_ID":
			hop1_nodes, hop1_edges = self._query_1hop_from_user_dicts(
				ctx, seed_value, allowed_secondary, hide_super_nodes, overlay
			)
			total_neighbors = len(hop1_nodes)
			hop1_nodes.sort(key=self._rank_sort_key)
			if len(hop1_nodes) > MAX_CANVAS_NODES - 1:
				hop1_nodes = hop1_nodes[: MAX_CANVAS_NODES - 1]
				canvas_limit_reached = True
			for n in hop1_nodes:
				nodes_by_id[n["id"]] = n
			for e in hop1_edges:
				if e["source"] in nodes_by_id and e["target"] in nodes_by_id:
					edges_by_id[e["id"]] = e

			if hops == 2 and len(nodes_by_id) < MAX_CANVAS_NODES:
				hop2_candidates: dict[str, dict[str, Any]] = {}
				hop2_edges: list[dict[str, Any]] = []
				for sec in hop1_nodes:
					u_nodes, u_edges = self._query_1hop_from_secondary_dicts(
						ctx, sec["entity_type"], sec["entity_value"], overlay
					)
					if len(u_nodes) > MAX_EXPAND_NEIGHBORS:
						truncated_neighbors = True
					u_nodes.sort(key=self._rank_sort_key)
					for un in u_nodes[:MAX_EXPAND_NEIGHBORS]:
						if un["id"] not in nodes_by_id:
							hop2_candidates[un["id"]] = un
					hop2_edges.extend(u_edges)

				remaining = MAX_CANVAS_NODES - len(nodes_by_id)
				ranked_hop2 = sorted(hop2_candidates.values(), key=self._rank_sort_key)
				if len(ranked_hop2) > remaining:
					ranked_hop2 = ranked_hop2[:remaining]
					canvas_limit_reached = True
				for n in ranked_hop2:
					nodes_by_id[n["id"]] = n
				for e in hop2_edges:
					if e["source"] in nodes_by_id and e["target"] in nodes_by_id:
						edges_by_id[e["id"]] = e
		else:
			hop1_users, hop1_edges = self._query_1hop_from_secondary_dicts(ctx, seed_type, seed_value, overlay)
			total_neighbors = len(hop1_users)
			hop1_users.sort(key=self._rank_sort_key)
			if total_neighbors > MAX_EXPAND_NEIGHBORS:
				truncated_neighbors = True
			cap_1 = min(MAX_EXPAND_NEIGHBORS, MAX_CANVAS_NODES - 1)
			selected_users = hop1_users[:cap_1]
			if len(hop1_users) > MAX_CANVAS_NODES - 1:
				canvas_limit_reached = True
			for n in selected_users:
				nodes_by_id[n["id"]] = n
			for e in hop1_edges:
				if e["source"] in nodes_by_id and e["target"] in nodes_by_id:
					edges_by_id[e["id"]] = e

			if hops == 2 and len(nodes_by_id) < MAX_CANVAS_NODES:
				hop2_candidates = {}
				hop2_edges = []
				for u_node in selected_users:
					s_nodes, s_edges = self._query_1hop_from_user_dicts(
						ctx, u_node["entity_value"], allowed_secondary, hide_super_nodes, overlay
					)
					for sn in s_nodes:
						if sn["id"] not in nodes_by_id:
							hop2_candidates[sn["id"]] = sn
					hop2_edges.extend(s_edges)
				remaining = MAX_CANVAS_NODES - len(nodes_by_id)
				ranked_hop2 = sorted(hop2_candidates.values(), key=self._rank_sort_key)
				if len(ranked_hop2) > remaining:
					ranked_hop2 = ranked_hop2[:remaining]
					canvas_limit_reached = True
				for n in ranked_hop2:
					nodes_by_id[n["id"]] = n
				for e in hop2_edges:
					if e["source"] in nodes_by_id and e["target"] in nodes_by_id:
						edges_by_id[e["id"]] = e

		patterns = self._detect_patterns(ctx, nodes_by_id, overlay)

		notices: list[str] = []
		if truncated_neighbors:
			notices.append(
				f"Thực thể có {total_neighbors} liên kết. Hệ thống đang hiển thị tối đa {MAX_EXPAND_NEIGHBORS} liên kết có điểm rủi ro cao nhất."
			)
		if canvas_limit_reached:
			notices.append(f"Đã chạm giới hạn hiển thị tối đa {MAX_CANVAS_NODES} nút đồng thời trên đồ thị (BR-IV-05).")

		nodes_list = sorted(nodes_by_id.values(), key=lambda n: (0 if n["is_seed"] else 1, self._rank_sort_key(n)))
		edges_list = sorted(edges_by_id.values(), key=lambda e: (-e["flagged_tx_count"], -e["tx_count"], e["id"]))
		flagged_nodes = sum(1 for n in nodes_list if n["risk_status"] in ("CRITICAL", "WARNING"))
		return {
			"available": True,
			"message": None,
			"seed_node_id": seed_node_id,
			"hops": hops,
			"days": days,
			"nodes": nodes_list,
			"edges": edges_list,
			"patterns": patterns,
			"stats": {
				"node_count": len(nodes_list),
				"edge_count": len(edges_list),
				"pattern_count": len(patterns),
				"flagged_node_count": flagged_nodes,
			},
			"truncated_neighbors": truncated_neighbors,
			"total_neighbors": total_neighbors,
			"canvas_limit_reached": canvas_limit_reached,
			"notice": " ".join(notices) if notices else None,
		}

	def expand_node(
		self,
		project_id: UUID,
		jobs: Sequence[DetectionJob],
		entity_type: str,
		entity_value: str,
		existing_node_ids: Sequence[str],
		overlay: Optional[LiveRiskOverlay] = None,
		days: int = 90,
		entity_types: Optional[Sequence[str]] = None,
		hide_super_nodes: bool = False,
		artifact_path: Optional[str] = None,
	) -> dict[str, Any]:
		entity_type = self._validate_entity_type(entity_type)
		entity_value = entity_value.strip()
		if not entity_value:
			raise ValueError("entity_value is required")

		self._ensure_engine_available()
		overlay = overlay or LiveRiskOverlay()
		center_node_id = make_node_id(entity_type, entity_value)
		ctx = GraphQueryContext(project_id=project_id, jobs=tuple(jobs), days=days, artifact_path=artifact_path)
		snapshot = self.engine.prepare_query(ctx)
		if not snapshot.available:
			return {
				"available": False,
				"message": snapshot.message,
				"center_node_id": center_node_id,
				"added_nodes": [],
				"added_edges": [],
				"patterns": [],
				"truncated_neighbors": False,
				"total_neighbors": 0,
				"canvas_limit_reached": False,
				"notice": snapshot.message,
			}

		existing_set = set(existing_node_ids)
		existing_set.add(center_node_id)
		allowed_secondary = self._normalize_secondary_filter(entity_types)

		center_node = self._fetch_node_dict(ctx, entity_type, entity_value, overlay)
		if center_node is None:
			return {
				"available": True,
				"message": None,
				"center_node_id": center_node_id,
				"added_nodes": [],
				"added_edges": [],
				"patterns": [],
				"truncated_neighbors": False,
				"total_neighbors": 0,
				"canvas_limit_reached": False,
				"notice": "Không tìm thấy nút cần mở rộng trong dữ liệu hiện tại.",
			}

		if entity_type == "USER_ID":
			neighbors, raw_edges = self._query_1hop_from_user_dicts(
				ctx, entity_value, allowed_secondary, hide_super_nodes, overlay
			)
		else:
			neighbors, raw_edges = self._query_1hop_from_secondary_dicts(
				ctx, entity_type, entity_value, overlay
			)

		total_neighbors = len(neighbors)
		candidates = [n for n in neighbors if n["id"] not in existing_set]
		candidates.sort(key=self._rank_sort_key)

		remaining_canvas = max(0, MAX_CANVAS_NODES - len(existing_set))
		truncated_neighbors = len(candidates) > MAX_EXPAND_NEIGHBORS
		cap = min(MAX_EXPAND_NEIGHBORS, remaining_canvas)
		added_nodes = candidates[:cap]
		canvas_limit_reached = remaining_canvas == 0 or (
			len(candidates) > remaining_canvas and remaining_canvas <= MAX_EXPAND_NEIGHBORS
		)

		known_ids = existing_set | {n["id"] for n in added_nodes}
		added_edges = [
			e for e in raw_edges if e["source"] in known_ids and e["target"] in known_ids
		]

		pattern_scope = {center_node_id: center_node, **{n["id"]: n for n in added_nodes}}
		patterns = self._detect_patterns(ctx, pattern_scope, overlay)

		notices: list[str] = []
		if truncated_neighbors:
			notices.append(
				f"Thực thể này có {total_neighbors} liên kết. Hệ thống đang hiển thị {MAX_EXPAND_NEIGHBORS} liên kết có điểm rủi ro cao nhất để đảm bảo hiệu năng trực quan."
			)
		if canvas_limit_reached:
			notices.append(f"Đã đạt giới hạn tối đa {MAX_CANVAS_NODES} nút trên Canvas (BR-IV-05).")

		return {
			"available": True,
			"message": None,
			"center_node_id": center_node_id,
			"added_nodes": added_nodes,
			"added_edges": added_edges,
			"patterns": patterns,
			"truncated_neighbors": truncated_neighbors,
			"total_neighbors": total_neighbors,
			"canvas_limit_reached": canvas_limit_reached,
			"notice": " ".join(notices) if notices else None,
		}

	def get_edge_transactions(
		self,
		project_id: UUID,
		jobs: Sequence[DetectionJob],
		user_id: str,
		entity_type: str,
		entity_value: str,
		overlay: Optional[LiveRiskOverlay] = None,
		days: int = 90,
		limit: int = 100,
		artifact_path: Optional[str] = None,
	) -> dict[str, Any]:
		user_id = user_id.strip()
		entity_value = entity_value.strip()
		if not user_id or not entity_value:
			raise ValueError("user_id and entity_value are required")
		normalized_type = self._validate_entity_type(entity_type, secondary_only=True)
		overlay = overlay or LiveRiskOverlay()

		available, message, total, raw_rows = self.fact_source.query_edge_transactions(
			project_id=project_id,
			jobs=jobs,
			user_id=user_id,
			entity_type=normalized_type,
			entity_value=entity_value,
			days=days,
			limit=max(1, int(limit)),
			artifact_path=artifact_path,
		)
		if not available:
			return {
				"available": False,
				"message": message or "Chưa có dữ liệu giao dịch cho cạnh liên kết này.",
				"user_id": user_id,
				"entity_type": normalized_type,
				"entity_value": entity_value,
				"total": 0,
				"transactions": [],
			}

		transactions = []
		for row in raw_rows:
			ev_str = str(row["event_id"])
			transactions.append({
				"event_id": ev_str,
				"job_id": str(row.get("job_id") or ""),
				"user_id": str(row["user_id"]),
				"tx_timestamp": str(row.get("tx_timestamp") or ""),
				"amount": float(row.get("amount", 0.0)),
				"model_score": float(row.get("model_score", 0.0)),
				"final_action": str(row.get("final_action") or "ALLOW"),
				"is_flagged": bool(row.get("is_flagged", False)),
				"rule_codes": list(row.get("rule_codes") or []),
				"case_id": overlay.event_case_ids.get(ev_str),
			})

		return {
			"available": True,
			"message": None,
			"user_id": user_id,
			"entity_type": normalized_type,
			"entity_value": entity_value,
			"total": int(total),
			"transactions": transactions,
		}


__all__ = [
	"DEFAULT_SUPER_NODE_DEGREE",
	"INetworkGraphService",
	"LiveRiskOverlay",
	"MAX_CANVAS_NODES",
	"MAX_EXPAND_NEIGHBORS",
	"MISSING_ENTITY_MESSAGE",
	"NetworkGraphService",
	"SECONDARY_ENTITY_SPECS",
	"SUPPORTED_ENTITY_TYPES",
	"make_node_id",
	"split_node_id",
]
