import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { API, server } from '@/test/server';
import { renderWithProviders } from '@/test/renderWithProviders';
import { Route, Routes } from 'react-router-dom';
import { DatasetHubView } from './DatasetHubView';
import { DataPipelineWorkspace } from './DataPipelineWorkspace';
import { TrainingWizardView } from '../model/TrainingWizardView';
import { storageApi } from '@/api/storageApi';
import { datasetApi } from '@/api/datasetApi';
import { detectionApi } from '@/api/detectionApi';
import { insightReportApi } from '@/api/insightReportApi';
import { ACCESS_TOKEN_KEY } from '@/api/client';

// Covers ISS-005 (R1): headings and primary action use Vietnamese only.
describe('DatasetHubView', () => {
	beforeEach(() => {
		localStorage.clear();
		(storageApi as any).clearStorageTypeCache?.();
	});

	afterEach(() => {
		delete (window as any).electronAPI;
		vi.restoreAllMocks();
	});

	it('test_dataset_hub_headings_are_vietnamese', async () => {
		server.use(http.get(`${API}/v1/datasets`, () => HttpResponse.json({ success: true, data: { items: [], nextCursor: null } })));

		renderWithProviders(<DatasetHubView />);

		expect((await screen.findAllByText('Quản lý dữ liệu')).length).toBeGreaterThan(0);
		expect(screen.getByText('Nhập tập dữ liệu')).toBeInTheDocument();
		expect(screen.getByText('Tổng số tập dữ liệu')).toBeInTheDocument();
		expect(screen.queryByText(/94\.8/)).not.toBeInTheDocument();
		expect(screen.queryByText('OPTIMAL')).not.toBeInTheDocument();
		expect(screen.getByText('Chưa có điểm đánh giá')).toBeInTheDocument();
	});

	it('test_dataset_hub_renders_real_average_quality_score', async () => {
		server.use(
			http.get(`${API}/v1/projects`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [
							{
								project_id: 'proj-q',
								project_name: 'Quality Project',
								status: 'ACTIVE',
								is_schema_locked: false,
								datasets_count: 2,
								rules_count: 0,
								models_count: 0,
								created_at: '2026-12-01T00:00:00Z',
							},
						],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/datasets`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [
							{
								dataset_id: 'ds-q1',
								project_id: 'proj-q',
								dataset_name: 'tx_q1',
								status: 'ACTIVE',
								latest_stage: 'MAPPED',
								quality_score: 80,
								artifacts_count: 2,
								created_at: '2026-12-01T00:00:00Z',
							},
							{
								dataset_id: 'ds-q2',
								project_id: 'proj-q',
								dataset_name: 'tx_q2',
								status: 'ACTIVE',
								latest_stage: 'PRE_PROCESSED',
								quality_score: 90,
								artifacts_count: 3,
								created_at: '2026-12-02T00:00:00Z',
							},
						],
						nextCursor: null,
					},
				})
			)
		);

		renderWithProviders(<DatasetHubView />);

		expect(await screen.findByText('85.0 / 100')).toBeInTheDocument();
		expect(screen.getByText('Trung bình trên 2 tập dữ liệu')).toBeInTheDocument();
		expect(screen.queryByText(/94\.8/)).not.toBeInTheDocument();
	});

	// Covers ISS-036: Browser S3 mode uses presigned upload and does not fabricate ../datasets/ paths.
	it('test_dataset_import_uses_presigned_upload_when_storage_is_s3', async () => {
		let presignBody: any = null;
		let uploadedToS3 = false;
		let importBody: any = null;

		server.use(
			http.get(`${API}/v1/datasets`, () => HttpResponse.json({ success: true, data: { items: [], nextCursor: null } })),
			http.get(`${API}/health`, () =>
				HttpResponse.json({
					status: 'healthy',
					storage: { status: 'ready', type: 's3' },
				})
			),
			http.post(`${API}/v1/storage/presigned-upload`, async ({ request }) => {
				presignBody = await request.json();
				return HttpResponse.json({
					success: true,
					data: {
						upload_url: 'https://s3.example.test/bucket/uploads/dataset_raw/tx.csv?sig=1',
						object_key: 'uploads/dataset_raw/tx.csv',
						expires_in: 900,
					},
				});
			}),
			http.put('https://s3.example.test/bucket/uploads/dataset_raw/tx.csv', () => {
				uploadedToS3 = true;
				return new HttpResponse(null, { status: 200 });
			}),
			http.post(`${API}/v1/datasets/import`, async ({ request }) => {
				importBody = await request.json();
				return HttpResponse.json(
					{
						success: true,
						data: {
							dataset_id: 'ds-1',
							dataset_name: importBody.dataset_name,
							status: 'IMPORTED',
						},
					},
					{ status: 201 }
				);
			})
		);

		const { container } = renderWithProviders(<DatasetHubView />);
		fireEvent.click(await screen.findByText('Nhập tập dữ liệu'));

		const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
		expect(fileInput).toBeTruthy();
		expect(fileInput.getAttribute('accept')).toContain('.pq');
		expect(fileInput.getAttribute('accept')).toContain('.txt');

		const csvFile = new File(['step,amount\n1,100\n'], 'tx.csv', { type: 'text/csv' });
		fireEvent.change(fileInput, { target: { files: [csvFile] } });

		fireEvent.click(screen.getByText('Tiếp tục'));

		await waitFor(() => {
			expect(importBody).not.toBeNull();
		});
		expect(presignBody?.purpose).toBe('dataset_raw');
		expect(uploadedToS3).toBe(true);
		expect(importBody.file_path).toBe('uploads/dataset_raw/tx.csv');
		expect(importBody.user_id).toBeUndefined();
	});

	// Covers ISS-036: Electron local mode skips presigned upload and sends native file path.
	it('test_dataset_import_uses_native_path_in_electron_local_mode', async () => {
		let presignCalled = false;
		let importBody: any = null;

		(window as any).electronAPI = {
			getPathForFile: () => '/Users/alice/tx.csv',
		};

		server.use(
			http.get(`${API}/v1/datasets`, () => HttpResponse.json({ success: true, data: { items: [], nextCursor: null } })),
			http.get(`${API}/health`, () =>
				HttpResponse.json({
					status: 'healthy',
					storage: { status: 'ready', type: 'local_filesystem' },
				})
			),
			http.post(`${API}/v1/storage/presigned-upload`, () => {
				presignCalled = true;
				return HttpResponse.json({ success: true, data: {} });
			}),
			http.post(`${API}/v1/datasets/import`, async ({ request }) => {
				importBody = await request.json();
				return HttpResponse.json(
					{
						success: true,
						data: {
							dataset_id: 'ds-2',
							dataset_name: importBody.dataset_name,
							status: 'IMPORTED',
						},
					},
					{ status: 201 }
				);
			})
		);

		const { container } = renderWithProviders(<DatasetHubView />);
		fireEvent.click(await screen.findByText('Nhập tập dữ liệu'));

		const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
		const csvFile = new File(['step,amount\n1,100\n'], 'tx.csv', { type: 'text/csv' });
		fireEvent.change(fileInput, { target: { files: [csvFile] } });

		fireEvent.click(screen.getByText('Tiếp tục'));

		await waitFor(() => {
			expect(importBody).not.toBeNull();
		});
		expect(presignCalled).toBe(false);
		expect(importBody.file_path).toBe('/Users/alice/tx.csv');
	});

	// Covers ISS-036: All exports use presigned URLs on S3 (including HTML reports) and authenticated axios on local.
	it('test_exports_use_presigned_url_on_s3_and_authenticated_axios_on_local', async () => {
		const triggerSpy = vi
			.spyOn(storageApi, 'triggerBrowserDownload')
			.mockImplementation(() => {});
		const windowOpenSpy = vi.spyOn(window, 'open').mockImplementation(() => null);
		vi.spyOn(window.URL, 'createObjectURL').mockReturnValue('blob:mock-url');
		vi.spyOn(window.URL, 'revokeObjectURL').mockImplementation(() => {});

		let reportPresignedHtmlCalled = false;
		const localAuthHeaders: Array<string | null> = [];
		const exportReq = {
			include_train: true,
			include_test: true,
			include_pipeline: false,
			include_schema: true,
			file_format: 'csv',
		};

		// 1. S3 mode
		server.use(
			http.get(`${API}/health`, () =>
				HttpResponse.json({ status: 'healthy', storage: { status: 'ready', type: 's3' } })
			),
			http.post(`${API}/v1/datasets/ds-1/artifacts/art-1/export`, () =>
				HttpResponse.json({
					success: true,
					data: {
						download_url: 'https://s3.example.test/dataset.zip',
						object_key: 'exports/dataset.zip',
						filename: 'dataset.zip',
						expires_in: 900,
					},
				})
			),
			http.get(`${API}/v1/detection/jobs/job-1/export`, () =>
				HttpResponse.json({
					success: true,
					data: {
						download_url: 'https://s3.example.test/detection.csv',
						object_key: 'exports/detection.csv',
						filename: 'detection.csv',
						expires_in: 900,
					},
				})
			),
			http.get(`${API}/v1/reports/export`, ({ request }) => {
				const url = new URL(request.url);
				if (url.searchParams.get('presigned') === 'true' && url.searchParams.get('file_format') === 'html') {
					reportPresignedHtmlCalled = true;
				}
				return HttpResponse.json({
					success: true,
					data: {
						download_url: 'https://s3.example.test/report.html',
						object_key: 'exports/report.html',
						filename: 'report.html',
						expires_in: 900,
					},
				});
			})
		);

		await datasetApi.exportDataset('ds-1', 'art-1', exportReq);
		await detectionApi.exportResults({ jobId: 'job-1', projectId: 'proj-1', fileFormat: 'csv' });
		await insightReportApi.exportReport({
			projectId: 'proj-1',
			template: 'EXECUTIVE_AUDIT_REPORT',
			format: 'html',
		});

		expect(reportPresignedHtmlCalled).toBe(true);
		expect(triggerSpy).toHaveBeenCalledWith('https://s3.example.test/dataset.zip', 'dataset.zip');
		expect(triggerSpy).toHaveBeenCalledWith('https://s3.example.test/detection.csv', 'detection.csv');
		expect(triggerSpy).toHaveBeenCalledWith('https://s3.example.test/report.html', 'report.html');

		// 2. Local mode with Bearer token
		(storageApi as any).clearStorageTypeCache?.();
		localStorage.setItem(ACCESS_TOKEN_KEY, 'test-jwt-token');

		server.use(
			http.get(`${API}/health`, () =>
				HttpResponse.json({
					status: 'healthy',
					storage: { status: 'ready', type: 'local_filesystem' },
				})
			),
			http.post(`${API}/v1/datasets/ds-1/artifacts/art-1/export`, ({ request }) => {
				localAuthHeaders.push(request.headers.get('authorization'));
				return new HttpResponse('zip-bytes', {
					status: 200,
					headers: { 'Content-Type': 'application/zip' },
				});
			}),
			http.get(`${API}/v1/detection/jobs/job-1/export`, ({ request }) => {
				localAuthHeaders.push(request.headers.get('authorization'));
				return new HttpResponse('col1,col2\n1,2\n', {
					status: 200,
					headers: { 'Content-Type': 'text/csv' },
				});
			}),
			http.get(`${API}/v1/reports/export`, ({ request }) => {
				localAuthHeaders.push(request.headers.get('authorization'));
				return new HttpResponse('<html><body>Report</body></html>', {
					status: 200,
					headers: { 'Content-Type': 'text/html' },
				});
			})
		);

		await datasetApi.exportDataset('ds-1', 'art-1', exportReq);
		await detectionApi.exportResults({ jobId: 'job-1', projectId: 'proj-1', fileFormat: 'csv' });
		await insightReportApi.exportReport({
			projectId: 'proj-1',
			template: 'EXECUTIVE_AUDIT_REPORT',
			format: 'html',
		});

		expect(windowOpenSpy).not.toHaveBeenCalled();
		expect(localAuthHeaders).toEqual([
			'Bearer test-jwt-token',
			'Bearer test-jwt-token',
			'Bearer test-jwt-token',
		]);
	});

	// Covers ISS-065: Archive/unarchive confirmation modal + "Hiển thị đã lưu trữ" filter toggle.
	it('test_dataset_archive_unarchive_and_filter_toggle', async () => {
		const archivedCalls: string[] = [];
		const unarchivedCalls: string[] = [];
		const includeArchivedQueries: Array<string | null> = [];
		let ds1Status: 'ACTIVE' | 'ARCHIVED' = 'ACTIVE';
		let ds2Status: 'ACTIVE' | 'ARCHIVED' = 'ARCHIVED';

		const buildDatasets = (includeArchived: boolean) => {
			const all = [
				{
					dataset_id: 'ds-active',
					project_id: 'proj-1',
					user_id: '00000000-0000-0000-0000-000000000001',
					dataset_name: 'active_tx.csv',
					status: ds1Status,
					archived_at: ds1Status === 'ARCHIVED' ? '2026-11-29T00:00:00Z' : null,
					contains_pii: false,
					latest_stage: 'RAW',
					artifacts_count: 1,
					created_at: '2026-11-29T00:00:00Z',
				},
				{
					dataset_id: 'ds-archived',
					project_id: 'proj-1',
					user_id: '00000000-0000-0000-0000-000000000001',
					dataset_name: 'archived_tx.csv',
					status: ds2Status,
					archived_at: ds2Status === 'ARCHIVED' ? '2026-11-29T00:00:00Z' : null,
					contains_pii: false,
					latest_stage: 'RAW',
					artifacts_count: 1,
					created_at: '2026-11-28T00:00:00Z',
				},
			];
			return includeArchived ? all : all.filter((d) => d.status !== 'ARCHIVED');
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
								is_schema_locked: false,
								datasets_count: 2,
								rules_count: 0,
								detection_jobs_count: 0,
								created_at: '2026-11-29T00:00:00Z',
								updated_at: '2026-11-29T00:00:00Z',
							},
						],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/datasets`, ({ request }) => {
				const url = new URL(request.url);
				const inc = url.searchParams.get('include_archived');
				includeArchivedQueries.push(inc);
				return HttpResponse.json({
					success: true,
					data: { items: buildDatasets(inc === 'true'), nextCursor: null },
				});
			}),
			http.post(`${API}/v1/datasets/:datasetId/archive`, ({ params }) => {
				const id = String(params.datasetId);
				archivedCalls.push(id);
				if (id === 'ds-active') ds1Status = 'ARCHIVED';
				return HttpResponse.json({
					success: true,
					data: buildDatasets(true).find((d) => d.dataset_id === id),
				});
			}),
			http.post(`${API}/v1/datasets/:datasetId/unarchive`, ({ params }) => {
				const id = String(params.datasetId);
				unarchivedCalls.push(id);
				if (id === 'ds-archived') ds2Status = 'ACTIVE';
				return HttpResponse.json({
					success: true,
					data: buildDatasets(true).find((d) => d.dataset_id === id),
				});
			})
		);

		renderWithProviders(<DatasetHubView />);

		expect(await screen.findByText('active_tx.csv')).toBeInTheDocument();
		expect(screen.queryByText('archived_tx.csv')).not.toBeInTheDocument();

		// Archive via modal
		fireEvent.click(screen.getByTitle('Lưu trữ tập dữ liệu'));
		expect(await screen.findByRole('dialog')).toBeInTheDocument();
		fireEvent.click(screen.getByRole('button', { name: 'Xác nhận lưu trữ' }));

		await waitFor(() => {
			expect(archivedCalls).toEqual(['ds-active']);
		});

		// Toggle "Hiển thị đã lưu trữ"
		fireEvent.click(screen.getByLabelText('Hiển thị đã lưu trữ'));
		expect(await screen.findByText('archived_tx.csv')).toBeInTheDocument();
		expect(includeArchivedQueries).toContain('true');

		// Restore archived dataset
		const restoreButtons = screen.getAllByTitle('Khôi phục tập dữ liệu');
		expect(restoreButtons.length).toBeGreaterThanOrEqual(1);
		fireEvent.click(restoreButtons[restoreButtons.length - 1]);
		await waitFor(() => {
			expect(unarchivedCalls).toEqual(['ds-archived']);
		});
	});
});

describe('Label Feedback UI integration', () => {
	it('test_dataset_hub_and_workspace_feedback_badges_sync_promote_combine', async () => {
		let combinePayload: Record<string, unknown> | null = null;
		let syncCalled = false;
		let promoteBody: Record<string, unknown> | null = null;
		let pendingReadiness: 'PENDING_LABELS' | 'READY' = 'PENDING_LABELS';

		const baseDatasets = () => [
			{
				dataset_id: 'ds-train-ready',
				project_id: 'proj-fb',
				user_id: '00000000-0000-0000-0000-000000000001',
				dataset_name: 'hist_train',
				status: 'ACTIVE',
				dataset_purpose: 'TRAINING',
				training_readiness: 'READY',
				contains_pii: false,
				latest_stage: 'MAPPED',
				artifacts_count: 2,
				created_at: '2026-12-01T00:00:00Z',
			},
			{
				dataset_id: 'ds-inf-ready',
				project_id: 'proj-fb',
				user_id: '00000000-0000-0000-0000-000000000001',
				dataset_name: 'dec_batch_inf_ready',
				status: 'ACTIVE',
				dataset_purpose: 'INFERENCE',
				training_readiness: 'READY',
				contains_pii: false,
				latest_stage: 'MAPPED',
				artifacts_count: 2,
				latest_feedback_job: {
					job_id: 'job-ready-1',
					project_id: 'proj-fb',
					dataset_id: 'ds-inf-ready',
					trigger_source: 'AUTO_POLLER',
					status: 'COMPLETED',
					source_watermark: 'wm-1',
					created_at: '2026-12-05T00:00:00Z',
				},
				created_at: '2026-12-02T00:00:00Z',
			},
			{
				dataset_id: 'ds-inf-pending',
				project_id: 'proj-fb',
				user_id: '00000000-0000-0000-0000-000000000001',
				dataset_name: 'dec_batch_inf_pending',
				status: 'ACTIVE',
				dataset_purpose: 'INFERENCE',
				training_readiness: pendingReadiness,
				contains_pii: false,
				latest_stage: 'MAPPED',
				artifacts_count: 2,
				created_at: '2026-12-03T00:00:00Z',
			},
		];

		server.use(
			http.get(`${API}/v1/projects`, () =>
				HttpResponse.json({
					success: true,
					data: {
						items: [
							{
								project_id: 'proj-fb',
								project_name: 'Feedback Project',
								status: 'ACTIVE',
								user_id: '00000000-0000-0000-0000-000000000001',
								is_schema_locked: true,
								datasets_count: 3,
								rules_count: 1,
								detection_jobs_count: 1,
								created_at: '2026-12-01T00:00:00Z',
								updated_at: '2026-12-01T00:00:00Z',
							},
						],
						nextCursor: null,
					},
				})
			),
			http.get(`${API}/v1/datasets`, () =>
				HttpResponse.json({
					success: true,
					data: { items: baseDatasets(), nextCursor: null },
				})
			),
			http.get(`${API}/v1/datasets/ingestion-runs`, () =>
				HttpResponse.json({ success: true, data: [] })
			),
			http.get(`${API}/v1/datasets/:datasetId`, ({ params }) => {
				const id = String(params.datasetId);
				const ds = baseDatasets().find((d) => d.dataset_id === id) ?? baseDatasets()[2];
				return HttpResponse.json({
					success: true,
					data: {
						dataset: ds,
						artifacts: [
							{
								artifact_id: `raw-${id}`,
								dataset_id: id,
								parent_artifact_id: null,
								pipeline_stage: 'RAW',
								storage_path: `datasets/${id}/raw`,
								output_paths: { raw: `datasets/${id}/raw/raw.parquet` },
								created_at: '2026-12-03T00:00:00Z',
							},
							{
								artifact_id: `mapped-${id}`,
								dataset_id: id,
								parent_artifact_id: `raw-${id}`,
								pipeline_stage: 'MAPPED',
								storage_path: `datasets/${id}/mapped`,
								output_paths: { mapped: `datasets/${id}/mapped/mapped.parquet` },
								created_at: '2026-12-03T01:00:00Z',
							},
							{
								artifact_id: `fe-${id}`,
								dataset_id: id,
								parent_artifact_id: `mapped-${id}`,
								pipeline_stage: 'FEATURE_ENGINEERED',
								validation_status: 'PASSED',
								storage_path: `datasets/${id}/fe`,
								output_paths: { train: `datasets/${id}/fe/train.parquet` },
								created_at: '2026-12-03T02:00:00Z',
							},
						],
						lineage: { dataset_id: id, nodes: [], edges: [] },
					},
				});
			}),
			http.get(`${API}/v1/datasets/ds-inf-pending/feedback-jobs`, () =>
				HttpResponse.json({
					success: true,
					data: [
						{
							job_id: 'fb-job-1',
							project_id: 'proj-fb',
							dataset_id: 'ds-inf-pending',
							trigger_source: 'AUTO_POLLER',
							status: 'COMPLETED',
							source_watermark: 'wm-p1',
							summary: {
								verified_fraud_count: 3,
								verified_legit_count: 2,
								allow_matured_count: 45,
								open_case_count: 4,
								flagged_unsent_count: 1,
								total_labeled_rows: 50,
								failed_reasons: ['Cần xác minh thêm ca điều tra (hiện đạt 5/10).'],
							},
							created_at: '2026-12-05T10:00:00Z',
							completed_at: '2026-12-05T10:00:05Z',
						},
					],
				})
			),
			http.post(`${API}/v1/datasets/ds-inf-pending/feedback-sync`, () => {
				syncCalled = true;
				return HttpResponse.json(
					{
						success: true,
						data: {
							job_id: 'fb-job-manual',
							project_id: 'proj-fb',
							dataset_id: 'ds-inf-pending',
							trigger_source: 'MANUAL',
							status: 'COMPLETED',
							source_watermark: 'wm-p1',
							created_at: '2026-12-05T10:05:00Z',
						},
					},
					{ status: 202 }
				);
			}),
			http.post(`${API}/v1/datasets/ds-inf-pending/promote-readiness`, async ({ request }) => {
				promoteBody = (await request.json()) as Record<string, unknown>;
				pendingReadiness = 'READY';
				return HttpResponse.json({
					success: true,
					data: {
						dataset: baseDatasets()[2],
						feedback_job: {
							job_id: 'fb-job-promote',
							project_id: 'proj-fb',
							dataset_id: 'ds-inf-pending',
							trigger_source: 'MANUAL_PROMOTE',
							status: 'COMPLETED',
							source_watermark: 'wm-p2',
							created_at: '2026-12-05T10:06:00Z',
						},
					},
				});
			}),
			http.post(`${API}/v1/datasets/combine`, async ({ request }) => {
				combinePayload = (await request.json()) as Record<string, unknown>;
				return HttpResponse.json(
					{
						success: true,
						data: {
							dataset: {
								dataset_id: 'ds-combined-1',
								project_id: 'proj-fb',
								user_id: '00000000-0000-0000-0000-000000000001',
								dataset_name: combinePayload.dataset_name,
								dataset_purpose: 'TRAINING',
								training_readiness: 'READY',
								contains_pii: false,
								artifacts_count: 1,
								created_at: '2026-12-05T10:10:00Z',
							},
							artifacts: [],
							lineage: { dataset_id: 'ds-combined-1', nodes: [], edges: [] },
						},
					},
					{ status: 201 }
				);
			}),
			http.get(`${API}/v1/training/models`, () =>
				HttpResponse.json({ success: true, data: { items: [], nextCursor: null } })
			),
			http.get(`${API}/v1/features`, () =>
				HttpResponse.json({ success: true, data: { items: [], nextCursor: null } })
			),
			http.get(`${API}/v1/feature-sets`, () =>
				HttpResponse.json({ success: true, data: { items: [], nextCursor: null } })
			),
			http.get(`${API}/v1/features/compatibility`, () =>
				HttpResponse.json({
					success: true,
					data: { available_columns: [], available_count: 0, unavailable_count: 0, items: [] },
				})
			)
		);

		// 1. DatasetHubView: badges, filters, and Combine Datasets flow
		const hubView = renderWithProviders(
			<Routes>
				<Route path="/datasets" element={<DatasetHubView />} />
				<Route path="/datasets/:datasetId" element={<div>Detail Redirected</div>} />
			</Routes>,
			{ initialEntries: ['/datasets'] }
		);

		expect(await screen.findByText('hist_train')).toBeInTheDocument();
		expect(screen.getByText('dec_batch_inf_ready')).toBeInTheDocument();
		expect(screen.getByText('dec_batch_inf_pending')).toBeInTheDocument();
		expect(screen.getAllByText('Inference').length).toBeGreaterThanOrEqual(2);
		expect(screen.getAllByText('Chờ nhãn').length).toBeGreaterThanOrEqual(1);

		// Filter to Inference datasets
		fireEvent.click(screen.getByRole('button', { name: /Inference \(2\)/i }));
		await waitFor(() => expect(screen.queryByText('hist_train')).not.toBeInTheDocument());
		expect(await screen.findByText('dec_batch_inf_ready')).toBeInTheDocument();

		// Reset to all sources, select both READY datasets & open Combine modal
		fireEvent.click(screen.getByRole('button', { name: /Tất cả nguồn/i }));
		expect(await screen.findByText('hist_train')).toBeInTheDocument();
		fireEvent.click(screen.getByLabelText('Chọn tập dữ liệu hist_train'));
		fireEvent.click(screen.getByLabelText('Chọn tập dữ liệu dec_batch_inf_ready'));

		const combineBtn = await screen.findByRole('button', { name: /Gộp tập dữ liệu \(2\)/i });
		fireEvent.click(combineBtn);
		expect(await screen.findByRole('dialog')).toBeInTheDocument();

		fireEvent.change(screen.getByLabelText(/Tên mã tập dữ liệu mới/i), {
			target: { value: 'combined_loop_v2' },
		});
		fireEvent.click(screen.getByRole('button', { name: /Gộp thành tập huấn luyện mới/i }));

		await waitFor(() => expect(combinePayload).not.toBeNull());
		const sentCombine = combinePayload as unknown as Record<string, unknown>;
		expect(sentCombine.dataset_ids).toEqual(['ds-train-ready', 'ds-inf-ready']);
		expect(sentCombine.dataset_name).toBe('combined_loop_v2');
		hubView.unmount();

		// 2. DataPipelineWorkspace: FeedbackReadinessBanner + Sync Now + Promote
		const wsView = renderWithProviders(
			<Routes>
				<Route path="/datasets/:datasetId/workspace/:stepId" element={<DataPipelineWorkspace />} />
			</Routes>,
			{ initialEntries: ['/datasets/ds-inf-pending/workspace/step-feature-eng?artifactId=mapped-ds-inf-pending'] }
		);

		expect(await screen.findByText(/Chờ nhãn điều tra/i)).toBeInTheDocument();
		expect(screen.getByText(/Cần xác minh thêm ca điều tra/i)).toBeInTheDocument();

		fireEvent.click(screen.getByRole('button', { name: /Đồng bộ nhãn ngay/i }));
		await waitFor(() => expect(syncCalled).toBe(true));

		fireEvent.click(screen.getByRole('button', { name: /Mở khóa huấn luyện thủ công/i }));
		fireEvent.change(screen.getByLabelText(/Lý do mở khóa huấn luyện thủ công/i), {
			target: { value: 'Đã kiểm tra dữ liệu và đủ nhãn tối thiểu' },
		});
		fireEvent.click(screen.getByRole('button', { name: /Xác nhận mở khóa/i }));

		await waitFor(() => expect(promoteBody).not.toBeNull());
		const sentPromote = promoteBody as unknown as Record<string, unknown>;
		expect(sentPromote.reason).toBe('Đã kiểm tra dữ liệu và đủ nhãn tối thiểu');
		wsView.unmount();

		// 3. TrainingWizardView excludes PENDING_LABELS datasets when rendering selector
		pendingReadiness = 'PENDING_LABELS';
		const wizardView = renderWithProviders(<TrainingWizardView />);
		await waitFor(() => expect(screen.getByText(/dec_batch_inf_ready.*\[Inference · Đã phản hồi nhãn\]/i)).toBeInTheDocument());
		expect(screen.queryByText(/dec_batch_inf_pending/i)).not.toBeInTheDocument();
		expect(screen.getByText(/hist_train/i)).toBeInTheDocument();
		wizardView.unmount();
	});
});
