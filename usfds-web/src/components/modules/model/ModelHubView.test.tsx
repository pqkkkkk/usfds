import { describe, expect, it } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { API, server } from '@/test/server';
import { renderWithProviders } from '@/test/renderWithProviders';
import { ModelHubView } from './ModelHubView';

// Covers ISS-005 (R2): headings use Vietnamese copy only.
describe('ModelHubView', () => {
	it('test_model_hub_headings_are_vietnamese', async () => {
		server.use(
			http.get(`${API}/v1/training/models`, () => HttpResponse.json({ success: true, data: { items: [], nextCursor: null } })),
			http.get(`${API}/v1/training/runs`, () => HttpResponse.json({ success: true, data: { items: [], nextCursor: null } }))
		);

		renderWithProviders(<ModelHubView />);

		expect((await screen.findAllByText('Quản lý mô hình')).length).toBeGreaterThan(0);
	});

	it('ModelHubView renders partial data when per-model version fetch fails', async () => {
		server.use(
			http.get(`${API}/v1/projects`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [
							{
								project_id: 'proj-1',
								project_name: 'Project One',
								status: 'ACTIVE',
								created_at: '2026-11-16T00:00:00Z',
							},
						],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/training/models`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [
							{
								model_id: 'm1',
								model_name: 'Model Alpha',
								display_name: 'Model Alpha',
								description: '',
								model_type: 'BUILTIN',
								created_at: '2026-11-16T00:00:00Z',
							},
							{
								model_id: 'm2',
								model_name: 'Model Beta',
								display_name: 'Model Beta',
								description: '',
								model_type: 'BUILTIN',
								created_at: '2026-11-16T00:00:00Z',
							},
						],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/training/runs`, () => HttpResponse.json({ success: true, data: { items: [], nextCursor: null } })),
			http.get(`${API}/v1/training/models/m1/versions`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [
							{
								version_id: 'v1',
								model_id: 'm1',
								version: 'v1.0',
								status: 'APPROVED',
								is_active: true,
								created_at: '2026-11-16T00:00:00Z',
							},
						],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/training/models/m2/versions`, () =>
				HttpResponse.json({ detail: 'Lỗi tải phiên bản' }, { status: 500 })
			)
		);

		renderWithProviders(<ModelHubView />);

		expect(await screen.findByText('Model Alpha')).toBeInTheDocument();
		expect(screen.getByText('Model Beta')).toBeInTheDocument();
		fireEvent.click(screen.getByRole('button', { name: /Model Registry \(2\)/ }));
		expect(await screen.findByText('1 APPROVED')).toBeInTheDocument();
	});

	it('test_model_hub_passes_project_id_to_list_model_versions', async () => {
		const seenProjectQueries: Array<string | null> = [];
		server.use(
			http.get(`${API}/v1/projects`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [
							{
								project_id: 'proj-1',
								project_name: 'Project One',
								status: 'ACTIVE',
								created_at: '2026-11-16T00:00:00Z',
							},
						],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/training/models`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [
							{
								model_id: 'm1',
								model_name: 'random_forest',
								display_name: 'Random Forest',
								execution_type: 'BUILTIN',
								created_at: '2026-11-16T00:00:00Z',
							},
						],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/training/runs`, () => HttpResponse.json({ success: true, data: { items: [], nextCursor: null } })),
			http.get(`${API}/v1/training/models/m1/versions`, ({ request }) => {
				const url = new URL(request.url);
				seenProjectQueries.push(url.searchParams.get('project_id'));
				return HttpResponse.json({ success: true, data: { items: [], nextCursor: null } });
			})
		);

		renderWithProviders(<ModelHubView />);

		expect(await screen.findByText('Random Forest')).toBeInTheDocument();
		await waitFor(() => {
			expect(seenProjectQueries).toContain('proj-1');
		});
	});

	it('test_model_hub_displays_task105_metrics_with_legacy_fallback', async () => {
		server.use(
			http.get(`${API}/v1/projects`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [
							{
								project_id: 'proj-1',
								project_name: 'Project One',
								status: 'ACTIVE',
								created_at: '2026-11-28T00:00:00Z',
							},
						],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/training/models`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [
							{
								model_id: 'm1',
								model_name: 'xgboost',
								display_name: 'XGBoost',
								execution_type: 'BUILTIN',
								created_at: '2026-11-28T00:00:00Z',
							},
						],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/training/runs`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [
							{
								run_id: 'run-new',
								model_id: 'm1',
								run_name: 'Run TASK-105',
								status: 'COMPLETED',
								f1_score: 0.72,
								created_at: '2026-11-28T00:00:00Z',
								custom_metrics: {
									pr_auc: 0.8123,
									roc_auc: 0.9123,
									cp_at_100: 0.6543,
									precision_at_100: 0.55,
									best_mcc: 0.6812,
								},
							},
							{
								run_id: 'run-legacy',
								model_id: 'm1',
								run_name: 'Run Legacy',
								status: 'COMPLETED',
								f1_score: 0.61,
								created_at: '2026-11-20T00:00:00Z',
								custom_metrics: {
									pr_auc: 0.7,
									roc_auc: 0.8,
								},
							},
						],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/training/models/m1/versions`, () =>
				HttpResponse.json({ success: true, data: { items: [], nextCursor: null } })
			)
		);

		renderWithProviders(<ModelHubView />);

		expect((await screen.findAllByText('Run TASK-105')).length).toBeGreaterThanOrEqual(1);
		expect(screen.getByText('Run Legacy')).toBeInTheDocument();
		expect(screen.getByText('CP@100')).toBeInTheDocument();
		expect(screen.getByText('P@100')).toBeInTheDocument();
		expect(screen.getByText('Best MCC')).toBeInTheDocument();
		expect(screen.getAllByText('0.6543').length).toBeGreaterThanOrEqual(1);
		expect(screen.getByText('0.5500')).toBeInTheDocument();
		expect(screen.getByText('0.6812')).toBeInTheDocument();
		expect(screen.getAllByText('—').length).toBeGreaterThanOrEqual(3);
	});

	it('test_model_and_version_archive_unarchive_and_filter_toggle', async () => {
		const archivedModels: string[] = [];
		const unarchivedModels: string[] = [];
		const archivedVersions: string[] = [];
		const unarchivedVersions: string[] = [];
		const seenIncludeArchived: Array<string | null> = [];

		let customModelStatus: 'ACTIVE' | 'ARCHIVED' = 'ACTIVE';
		let archivedModelStatus: 'ACTIVE' | 'ARCHIVED' = 'ARCHIVED';
		let ver1Status: 'CANDIDATE' | 'ARCHIVED' = 'CANDIDATE';
		let ver2Status: 'DEPRECATED' | 'ARCHIVED' = 'ARCHIVED';

		const buildModels = (inc: boolean) => {
			const all = [
				{
					model_id: 'm-custom',
					project_id: 'proj-1',
					user_id: '00000000-0000-0000-0000-000000000001',
					model_name: 'custom_xgb',
					display_name: 'Custom XGB',
					execution_type: 'SCRIPT',
					status: customModelStatus,
					created_at: '2026-11-29T00:00:00Z',
				},
				{
					model_id: 'm-arch',
					project_id: 'proj-1',
					user_id: '00000000-0000-0000-0000-000000000001',
					model_name: 'old_model',
					display_name: 'Old Archived Model',
					execution_type: 'SCRIPT',
					status: archivedModelStatus,
					created_at: '2026-11-28T00:00:00Z',
				},
			];
			return inc ? all : all.filter((m) => m.status !== 'ARCHIVED');
		};

		const buildVersions = (inc: boolean) => {
			const all = [
				{
					version_id: 'ver-cand',
					model_id: 'm-custom',
					project_id: 'proj-1',
					user_id: '00000000-0000-0000-0000-000000000001',
					semver: '1.0.0',
					artifact_uri: '/tmp/v1.pkl',
					decision_threshold: 0.5,
					status: ver1Status,
					registered_at: '2026-11-29T00:00:00Z',
				},
				{
					version_id: 'ver-arch',
					model_id: 'm-custom',
					project_id: 'proj-1',
					user_id: '00000000-0000-0000-0000-000000000001',
					semver: '0.9.0',
					artifact_uri: '/tmp/v09.pkl',
					decision_threshold: 0.5,
					status: ver2Status,
					archived_from_status: 'DEPRECATED',
					registered_at: '2026-11-28T00:00:00Z',
				},
			];
			return inc ? all : all.filter((v) => v.status !== 'ARCHIVED');
		};

		server.use(
			http.get(`${API}/v1/projects`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [
							{
								project_id: 'proj-1',
								project_name: 'Project One',
								status: 'ACTIVE',
								user_id: '00000000-0000-0000-0000-000000000001',
								created_at: '2026-11-29T00:00:00Z',
							},
						],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/training/runs`, () =>
				HttpResponse.json({ success: true, data: { items: [], nextCursor: null } })
			),
			http.get(`${API}/v1/training/models`, ({ request }) => {
				const inc = new URL(request.url).searchParams.get('include_archived');
				seenIncludeArchived.push(inc);
				return HttpResponse.json({
					success: true,
					data: { items: buildModels(inc === 'true'), nextCursor: null },
				});
			}),
			http.get(`${API}/v1/training/models/:modelId/versions`, ({ params, request }) => {
				const inc = new URL(request.url).searchParams.get('include_archived') === 'true';
				if (params.modelId === 'm-custom') {
					return HttpResponse.json({
						success: true,
						data: { items: buildVersions(inc), nextCursor: null },
					});
				}
				return HttpResponse.json({ success: true, data: { items: [], nextCursor: null } });
			}),
			http.post(`${API}/v1/training/models/:modelId/archive`, ({ params }) => {
				const id = String(params.modelId);
				archivedModels.push(id);
				if (id === 'm-custom') customModelStatus = 'ARCHIVED';
				return HttpResponse.json({
					success: true,
					data: buildModels(true).find((m) => m.model_id === id),
				});
			}),
			http.post(`${API}/v1/training/models/:modelId/unarchive`, ({ params }) => {
				const id = String(params.modelId);
				unarchivedModels.push(id);
				if (id === 'm-arch') archivedModelStatus = 'ACTIVE';
				return HttpResponse.json({
					success: true,
					data: buildModels(true).find((m) => m.model_id === id),
				});
			}),
			http.post(`${API}/v1/training/models/:modelId/versions/:versionId/archive`, ({ params }) => {
				const vid = String(params.versionId);
				archivedVersions.push(vid);
				if (vid === 'ver-cand') ver1Status = 'ARCHIVED';
				return HttpResponse.json({
					success: true,
					data: buildVersions(true).find((v) => v.version_id === vid),
				});
			}),
			http.post(`${API}/v1/training/models/:modelId/versions/:versionId/unarchive`, ({ params }) => {
				const vid = String(params.versionId);
				unarchivedVersions.push(vid);
				if (vid === 'ver-arch') ver2Status = 'DEPRECATED';
				return HttpResponse.json({
					success: true,
					data: buildVersions(true).find((v) => v.version_id === vid),
				});
			})
		);

		renderWithProviders(<ModelHubView />);

		// Switch to Model Registry tab
		fireEvent.click(await screen.findByRole('button', { name: /Model Registry/i }));
		expect(await screen.findByText('Custom XGB')).toBeInTheDocument();
		expect(screen.queryByText('Old Archived Model')).not.toBeInTheDocument();

		// Expand model & archive candidate version via modal
		fireEvent.click(screen.getByText('Custom XGB'));
		expect(await screen.findByText('v1.0.0')).toBeInTheDocument();
		fireEvent.click(screen.getByTitle('Lưu trữ phiên bản'));
		expect(await screen.findByRole('dialog')).toBeInTheDocument();
		fireEvent.click(screen.getByRole('button', { name: 'Xác nhận lưu trữ' }));
		await waitFor(() => expect(archivedVersions).toEqual(['ver-cand']));

		// Archive model via modal
		fireEvent.click(screen.getByTitle('Lưu trữ mô hình'));
		expect(await screen.findByRole('dialog')).toBeInTheDocument();
		fireEvent.click(screen.getByRole('button', { name: 'Xác nhận lưu trữ' }));
		await waitFor(() => expect(archivedModels).toEqual(['m-custom']));

		// Toggle "Hiển thị đã lưu trữ"
		fireEvent.click(screen.getByLabelText('Hiển thị đã lưu trữ'));
		expect(await screen.findByText('Old Archived Model')).toBeInTheDocument();
		expect(seenIncludeArchived).toContain('true');

		// Restore archived model
		const restoreModelBtns = screen.getAllByTitle('Khôi phục mô hình');
		fireEvent.click(restoreModelBtns[restoreModelBtns.length - 1]);
		await waitFor(() => expect(unarchivedModels).toEqual(['m-arch']));

		// Restore archived version under Custom XGB (still expanded)
		const restoreVerBtns = await screen.findAllByTitle('Khôi phục phiên bản');
		fireEvent.click(restoreVerBtns[restoreVerBtns.length - 1]);
		await waitFor(() => expect(unarchivedVersions).toEqual(['ver-arch']));
	});
});
