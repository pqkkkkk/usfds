import { describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, useNavigate } from 'react-router-dom';
import { http, HttpResponse } from 'msw';
import type { ReactNode } from 'react';
import { API, server } from '@/test/server';
import { DATASET_DETAIL_QUERY_KEY } from './useDatasetDetail';
import { useDatasetPipeline } from './useDatasetPipeline';

// Covers ISS-005 (R1): step action labels are Vietnamese only.
// Alert texts (R2) are already Vietnamese and are not covered here.
function wrapper({ children }: { children: ReactNode }) {
	const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return (
		<QueryClientProvider client={queryClient}>
			<MemoryRouter>{children}</MemoryRouter>
		</QueryClientProvider>
	);
}

describe('useDatasetPipeline', () => {
	it('test_pipeline_proceed_and_back_labels_are_vietnamese', () => {
		const { result } = renderHook(() => useDatasetPipeline(undefined, 'step-profiling'), { wrapper });

		expect(result.current.proceedButtonText).toBe('Tiếp tục tới Ánh xạ lược đồ');
		expect(result.current.backButtonText).toBe('Quay lại nguồn gốc dữ liệu');
	});

	it('test_fe_mutation_forwards_active_mapped_artifact_and_invalidates_project_query', async () => {
		const datasetId = 'ds-1';
		const projectId = 'proj-1';
		const capturedFeBodies: Record<string, unknown>[] = [];

		const detailPayload = {
			dataset: {
				dataset_id: datasetId,
				project_id: projectId,
				user_id: 'user-1',
				dataset_name: 'tx_100k',
				contains_pii: false,
				created_at: '2026-11-28T00:00:00Z',
				artifacts_count: 5,
			},
			artifacts: [
				{
					artifact_id: 'raw-1',
					dataset_id: datasetId,
					parent_artifact_id: null,
					pipeline_stage: 'RAW',
					storage_path: 'datasets/ds-1/raw.csv',
					output_paths: { raw: 'datasets/ds-1/raw.csv' },
					created_at: '2026-11-28T01:00:00Z',
				},
				{
					artifact_id: 'mapped-1',
					dataset_id: datasetId,
					parent_artifact_id: 'raw-1',
					pipeline_stage: 'MAPPED',
					storage_path: 'datasets/ds-1/mapped-1',
					output_paths: { mapped: 'datasets/ds-1/mapped-1/mapped.parquet' },
					created_at: '2026-11-28T02:00:00Z',
				},
				{
					artifact_id: 'mapped-2',
					dataset_id: datasetId,
					parent_artifact_id: 'raw-1',
					pipeline_stage: 'MAPPED',
					storage_path: 'datasets/ds-1/mapped-2',
					output_paths: { mapped: 'datasets/ds-1/mapped-2/mapped.parquet' },
					created_at: '2026-11-28T03:00:00Z',
				},
				{
					artifact_id: 'fe-old',
					dataset_id: datasetId,
					parent_artifact_id: 'mapped-2',
					pipeline_stage: 'FEATURE_ENGINEERED',
					storage_path: 'datasets/ds-1/fe-old',
					output_paths: { train: 'datasets/ds-1/fe-old/train.parquet' },
					created_at: '2026-11-28T04:00:00Z',
				},
				{
					artifact_id: 'fe-latest',
					dataset_id: datasetId,
					parent_artifact_id: 'mapped-2',
					pipeline_stage: 'FEATURE_ENGINEERED',
					storage_path: 'datasets/ds-1/fe-latest',
					output_paths: { train: 'datasets/ds-1/fe-latest/train.parquet' },
					created_at: '2026-11-28T05:00:00Z',
				},
			],
			lineage: { dataset_id: datasetId, nodes: [], edges: [] },
		};

		const createdFeArtifact = {
			artifact_id: 'fe-new',
			dataset_id: datasetId,
			parent_artifact_id: 'mapped-2',
			pipeline_stage: 'FEATURE_ENGINEERED',
			storage_path: 'datasets/ds-1/fe-new',
			output_paths: { train: 'datasets/ds-1/fe-new/train.parquet' },
			created_at: '2026-11-28T06:00:00Z',
		};

		server.use(
			http.get(`${API}/v1/datasets/${datasetId}`, () =>
				HttpResponse.json({ success: true, statusCode: 200, data: detailPayload })
			),
			http.post(`${API}/v1/datasets/${datasetId}/feature-engineering`, async ({ request }) => {
				capturedFeBodies.push((await request.json()) as Record<string, unknown>);
				return HttpResponse.json({ success: true, statusCode: 201, data: createdFeArtifact }, { status: 201 });
			})
		);

		const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
		const setQueryDataSpy = vi.spyOn(queryClient, 'setQueryData');

		const customWrapper = ({ children }: { children: ReactNode }) => (
			<QueryClientProvider client={queryClient}>
				<MemoryRouter initialEntries={[`/datasets/${datasetId}/workspace/step-feature-eng?artifactId=mapped-2`]}>
					{children}
				</MemoryRouter>
			</QueryClientProvider>
		);

		const { result } = renderHook(
			() => useDatasetPipeline(datasetId, 'step-feature-eng', projectId),
			{ wrapper: customWrapper }
		);

		await waitFor(() => {
			expect(result.current.activeMappedArtifact?.artifact_id).toBe('mapped-2');
		});

		// Must pick latest FE artifact for activeMappedArtifact (not oldest fe-old)
		expect(result.current.activeFeArtifact?.artifact_id).toBe('fe-latest');

		await act(async () => {
			await result.current.executeFeatureEngineering({
				split: { time_column: 'timestamp', target_column: 'label', test_size: 0.2 },
				cleansing: { drop_duplicates: true },
				enable_amount_ratios: true,
				enable_hour_of_day: true,
				enable_velocity_features: false,
				velocity_windows: [1, 24],
			});
		});

		expect(capturedFeBodies).toHaveLength(1);
		expect(capturedFeBodies[0]?.mapped_artifact_id).toBe('mapped-2');
		expect(setQueryDataSpy).toHaveBeenCalledWith(
			[...DATASET_DETAIL_QUERY_KEY, projectId, datasetId],
			expect.any(Function)
		);
		expect(invalidateSpy).toHaveBeenCalledWith({
			queryKey: [...DATASET_DETAIL_QUERY_KEY, projectId, datasetId],
		});
	});

	it('test_switching_branch_after_session_mapping_uses_new_mapped_artifact', async () => {
		const datasetId = 'ds-branch';
		const projectId = 'proj-branch';
		const capturedFeBodies: Record<string, unknown>[] = [];

		const mapped1 = {
			artifact_id: 'mapped-1',
			dataset_id: datasetId,
			parent_artifact_id: 'raw-1',
			pipeline_stage: 'MAPPED' as const,
			storage_path: 'datasets/ds-branch/mapped-1',
			output_paths: { mapped: 'datasets/ds-branch/mapped-1/mapped.parquet' },
			created_at: '2026-11-28T02:00:00Z',
		};
		const mapped2 = {
			artifact_id: 'mapped-2',
			dataset_id: datasetId,
			parent_artifact_id: 'raw-1',
			pipeline_stage: 'MAPPED' as const,
			storage_path: 'datasets/ds-branch/mapped-2',
			output_paths: { mapped: 'datasets/ds-branch/mapped-2/mapped.parquet' },
			created_at: '2026-11-28T03:00:00Z',
		};
		const feOnMapped1 = {
			artifact_id: 'fe-1',
			dataset_id: datasetId,
			parent_artifact_id: 'mapped-1',
			pipeline_stage: 'FEATURE_ENGINEERED' as const,
			storage_path: 'datasets/ds-branch/fe-1',
			output_paths: { train: 'datasets/ds-branch/fe-1/train.parquet' },
			created_at: '2026-11-28T04:00:00Z',
		};
		const feOnMapped2 = {
			artifact_id: 'fe-2',
			dataset_id: datasetId,
			parent_artifact_id: 'mapped-2',
			pipeline_stage: 'FEATURE_ENGINEERED' as const,
			storage_path: 'datasets/ds-branch/fe-2',
			output_paths: { train: 'datasets/ds-branch/fe-2/train.parquet' },
			created_at: '2026-11-28T05:00:00Z',
		};

		const detailPayload = {
			dataset: {
				dataset_id: datasetId,
				project_id: projectId,
				user_id: 'user-1',
				dataset_name: 'tx_branch',
				contains_pii: false,
				created_at: '2026-11-28T00:00:00Z',
				artifacts_count: 4,
			},
			artifacts: [
				{
					artifact_id: 'raw-1',
					dataset_id: datasetId,
					parent_artifact_id: null,
					pipeline_stage: 'RAW',
					storage_path: 'datasets/ds-branch/raw.csv',
					output_paths: { raw: 'datasets/ds-branch/raw.csv' },
					created_at: '2026-11-28T01:00:00Z',
				},
				mapped1,
				mapped2,
				feOnMapped2,
			],
			lineage: { dataset_id: datasetId, nodes: [], edges: [] },
		};

		server.use(
			http.get(`${API}/v1/datasets/${datasetId}`, () =>
				HttpResponse.json({ success: true, statusCode: 200, data: detailPayload })
			),
			http.post(`${API}/v1/datasets/${datasetId}/feature-engineering`, async ({ request }) => {
				capturedFeBodies.push((await request.json()) as Record<string, unknown>);
				return HttpResponse.json({ success: true, statusCode: 201, data: feOnMapped2 }, { status: 201 });
			})
		);

		const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		const customWrapper = ({ children }: { children: ReactNode }) => (
			<QueryClientProvider client={queryClient}>
				<MemoryRouter initialEntries={[`/datasets/${datasetId}/workspace/step-feature-eng?artifactId=mapped-1`]}>
					{children}
				</MemoryRouter>
			</QueryClientProvider>
		);

		const { result } = renderHook(
			() => ({
				pipeline: useDatasetPipeline(datasetId, 'step-feature-eng', projectId),
				navigate: useNavigate(),
			}),
			{ wrapper: customWrapper }
		);

		await waitFor(() => {
			expect(result.current.pipeline.activeMappedArtifact?.artifact_id).toBe('mapped-1');
		});

		// Simulate session creation on mapped-1 (sets sessionMappedArtifact & sessionFeArtifact)
		act(() => {
			result.current.pipeline.handleMappingSuccess(mapped1);
			result.current.pipeline.handleFESuccess(feOnMapped1);
		});
		expect(result.current.pipeline.activeMappedArtifact?.artifact_id).toBe('mapped-1');
		expect(result.current.pipeline.activeFeArtifact?.artifact_id).toBe('fe-1');

		// Switch URL to a different MAPPED branch (mapped-2) while mounted
		act(() => {
			result.current.navigate(`/datasets/${datasetId}/workspace/step-feature-eng?artifactId=mapped-2`);
		});

		await waitFor(() => {
			expect(result.current.pipeline.activeMappedArtifact?.artifact_id).toBe('mapped-2');
		});
		expect(result.current.pipeline.activeFeArtifact?.artifact_id).toBe('fe-2');

		await act(async () => {
			await result.current.pipeline.executeFeatureEngineering({
				split: { time_column: 'timestamp', target_column: 'label', test_size: 0.2 },
				cleansing: { drop_duplicates: true },
				enable_amount_ratios: true,
				enable_hour_of_day: true,
				enable_velocity_features: false,
				velocity_windows: [1, 24],
			});
		});

		expect(capturedFeBodies).toHaveLength(1);
		expect(capturedFeBodies[0]?.mapped_artifact_id).toBe('mapped-2');
	});
});
