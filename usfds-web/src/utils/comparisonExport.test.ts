import { describe, expect, it } from 'vitest';
import type { ComparableTrainingRunItem } from '@/types/model';
import {
	escapeLatexText,
	exportComparisonToCsv,
	exportComparisonToLatex,
	exportComparisonToMarkdown,
	resolveRunMetricsAtThreshold,
} from './comparisonExport';

const SAMPLE_RUNS: ComparableTrainingRunItem[] = [
	{
		run_id: 'run-a',
		run_name: 'xgb_smote_50%',
		model_id: 'm-xgb',
		model_name: 'xgboost',
		display_name: 'XGBoost_v1',
		framework: 'xgboost',
		version_semver: '1.0.0',
		dataset_artifact_id: 'art-1',
		dataset_name: 'fraud_tx',
		duration_seconds: 12,
		created_at: '2026-12-18T10:00:00Z',
		default_threshold: 0.5,
		recommended_threshold: 0.42,
		hyperparameters: { n_estimators: 200 },
		preprocessing_config: null,
		selected_features: ['amount', 'velocity_1h'],
		custom_metrics: {
			pr_auc: 0.8512,
			roc_auc: 0.9412,
			pr_auc_at_0_2: 0.9011,
			f1_score: 0.781,
			f2_score: 0.79,
			best_mcc: 0.741,
			precision_at_100: 0.82,
			cp_at_100: 0.79,
		},
	},
	{
		run_id: 'run-b',
		run_name: 'rf_baseline',
		model_id: 'm-rf',
		model_name: 'random_forest',
		display_name: 'Random Forest & Trees',
		framework: 'sklearn',
		version_semver: '1.0.0',
		dataset_artifact_id: 'art-2',
		dataset_name: 'fraud_tx_v2',
		duration_seconds: 8,
		created_at: '2026-12-18T11:00:00Z',
		default_threshold: 0.5,
		recommended_threshold: 0.48,
		hyperparameters: { n_estimators: 100 },
		preprocessing_config: null,
		selected_features: null,
		custom_metrics: {
			pr_auc: 0.791,
			roc_auc: 0.951,
			pr_auc_at_0_2: 0.82,
			f1_score: 0.74,
			f2_score: 0.73,
			best_mcc: 0.68,
			precision_at_100: 0.76,
			cp_at_100: 0.72,
		},
	},
];

describe('comparisonExport (ISS-078)', () => {
	it('test_comparison_export_formats_and_latex_escaping', () => {
		const csv = exportComparisonToCsv(SAMPLE_RUNS, {
			thresholdMode: 'optimal',
			sharedThreshold: 0.5,
			sameDatasetArtifact: false,
		});
		expect(csv).toContain('"xgb_smote_50%"');
		expect(csv).toContain('"Random Forest & Trees"');
		expect(csv).toContain('0.8512');

		const md = exportComparisonToMarkdown(SAMPLE_RUNS, {
			thresholdMode: 'optimal',
			sharedThreshold: 0.5,
			sameDatasetArtifact: false,
		});
		expect(md).toContain('| Run');
		expect(md).toContain('tập dữ liệu khác nhau');
		expect(md).toContain('**0.8512**');

		const tex = exportComparisonToLatex(SAMPLE_RUNS, {
			thresholdMode: 'optimal',
			sharedThreshold: 0.5,
			sameDatasetArtifact: false,
		});
		expect(tex).toContain('\\toprule');
		expect(tex).toContain('\\midrule');
		expect(tex).toContain('\\bottomrule');
		expect(tex).toContain('xgb\\_smote\\_50\\%');
		expect(tex).toContain('Random Forest \\& Trees');
		expect(tex).toContain('\\textbf{0.8512}');
		expect(tex).toContain('\\textbf{0.9510}');

		// Single-pass LaTeX escaping must not double-escape braces inside \textbackslash{}
		expect(escapeLatexText('a\\b_{c}^d~e')).toBe('a\\textbackslash{}b\\_\\{c\\}\\^{}d\\~{}e');
	});

	it('resolves optimal F1/F2 at recommended_threshold and avoids falling back to optimal when grid missing in shared mode', () => {
		const runWithGrid: ComparableTrainingRunItem = {
			...SAMPLE_RUNS[0],
			recommended_threshold: 0.4,
			custom_metrics: {
				pr_auc: 0.85,
				roc_auc: 0.94,
				f1_score: 0.5, // default @ 0.50
				f2_score: 0.48,
				best_mcc: 0.77,
				recommended_thresholds: {
					best_f1: {
						threshold: 0.4,
						precision: 0.85,
						recall: 0.81,
						f1_score: 0.8295,
						f2_score: 0.8178,
						accuracy: 0.98,
						mcc: 0.77,
						tp: 81,
						fp: 14,
						fn: 19,
						tn: 886,
					},
				},
				threshold_tuning_grid: [
					{
						threshold: 0.4,
						precision: 0.85,
						recall: 0.81,
						f1_score: 0.8295,
						f2_score: 0.8178,
						accuracy: 0.98,
						mcc: 0.77,
						tp: 81,
						fp: 14,
						fn: 19,
						tn: 886,
					},
					{
						threshold: 0.6,
						precision: 0.9,
						recall: 0.61,
						f1_score: 0.7271,
						f2_score: 0.65,
						accuracy: 0.97,
						mcc: 0.69,
						tp: 61,
						fp: 7,
						fn: 39,
						tn: 893,
					},
				],
			},
		};

		const opt = resolveRunMetricsAtThreshold(runWithGrid, 'optimal', 0.5);
		expect(opt.threshold).toBe(0.4);
		expect(opt.f1_score).toBeCloseTo(0.8295, 4);

		const sharedMid = resolveRunMetricsAtThreshold(runWithGrid, 'shared', 0.5);
		expect(sharedMid.threshold).toBe(0.5);
		expect(sharedMid.f1_score).toBeCloseTo((0.8295 + 0.7271) / 2, 4);

		const missingGrid = resolveRunMetricsAtThreshold(SAMPLE_RUNS[1], 'shared', 0.5);
		expect(missingGrid.threshold).toBe(0.5);
		expect(missingGrid.f1_score).toBeNull();
		expect(missingGrid.best_mcc).toBeNull();
	});

	it('resolves best_f2, best_mcc, fpr_1, fpr_5, recall_at_fpr_1, and auc_pr_card', () => {
		const richRun: ComparableTrainingRunItem = {
			...SAMPLE_RUNS[0],
			custom_metrics: {
				pr_auc: 0.88,
				roc_auc: 0.96,
				auc_pr_card: 0.84,
				roc_curve: { fpr: [0, 0.01, 0.05, 1], tpr: [0, 0.62, 0.85, 1] },
				threshold_tuning_grid: [
					{ threshold: 0.25, precision: 0.5, recall: 0.9, f1_score: 0.64, f2_score: 0.78, accuracy: 0.94, mcc: 0.6, tp: 90, fp: 45, fn: 10, tn: 855 },
					{ threshold: 0.45, precision: 0.8, recall: 0.8, f1_score: 0.8, f2_score: 0.8, accuracy: 0.98, mcc: 0.77, tp: 80, fp: 20, fn: 20, tn: 880 },
					{ threshold: 0.75, precision: 0.92, recall: 0.6, f1_score: 0.73, f2_score: 0.64, accuracy: 0.98, mcc: 0.71, tp: 60, fp: 5, fn: 40, tn: 895 },
				],
			},
		};

		const f2 = resolveRunMetricsAtThreshold(richRun, 'best_f2', 0.5);
		expect(f2.threshold).toBe(0.45);
		expect(f2.auc_pr_card).toBe(0.84);
		expect(f2.recall_at_fpr_1).toBeCloseTo(0.62, 4);
		expect(f2.recall_at_fpr_5).toBeCloseTo(0.85, 4);

		const mcc = resolveRunMetricsAtThreshold(richRun, 'best_mcc', 0.5);
		expect(mcc.threshold).toBe(0.45);
		expect(mcc.mcc).toBe(0.77);

		const fpr1 = resolveRunMetricsAtThreshold(richRun, 'fpr_1', 0.5);
		expect(fpr1.threshold).toBe(0.75);
		expect(fpr1.fpr).toBeCloseTo(5 / 900, 5);

		const fpr5 = resolveRunMetricsAtThreshold(richRun, 'fpr_5', 0.5);
		expect(fpr5.threshold).toBe(0.25);
	});
});

