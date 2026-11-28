export interface ConfusionMatrix {
  tn: number;
  fp: number;
  fn: number;
  tp: number;
}

export interface ThresholdPoint {
  threshold: number;
  precision: number;
  recall: number;
  f1_score: number;
  f2_score: number;
  accuracy: number;
  mcc?: number;
  tp: number;
  fp: number;
  fn: number;
  tn: number;
}

export interface RecommendedThresholds {
  best_f1?: ThresholdPoint;
  best_f2?: ThresholdPoint;
  best_mcc?: ThresholdPoint;
  [key: string]: ThresholdPoint | undefined;
}

export interface ROCCurve {
  fpr: number[];
  tpr: number[];
  thresholds?: number[];
}

export interface PRCurve {
  precision: number[];
  recall: number[];
  thresholds?: number[];
}

export interface PrecisionAtKEntry {
  overall: number | null;
  daily_avg: number | null;
  days_evaluated: number;
}

export interface CardMetricsMeta {
  available?: boolean;
  card_column?: string | null;
  timestamp_column?: string | null;
  unique_cards?: number | null;
  fraud_cards?: number | null;
  days_evaluated?: number | null;
  n_cards?: number | null;
  n_fraud_cards?: number | null;
  n_days?: number | null;
}

export interface MetricsData {
  accuracy: number;
  precision: number;
  recall: number;
  f1_score: number;
  f2_score: number;
  mcc?: number;
  best_mcc?: number;
  confusion_matrix: ConfusionMatrix;
  roc_auc: number | null;
  pr_auc: number | null;
  precision_at_100?: number | null;
  precision_at_0_2_recall?: number | null;
  precision_at_k?: Record<string, PrecisionAtKEntry> | null;
  auc_pr_card?: number | null;
  cp_at_100?: number | null;
  card_precision_at_k?: Record<string, PrecisionAtKEntry> | null;
  card_metrics_meta?: CardMetricsMeta | null;
  pr_curve_card?: PRCurve | null;
  threshold_tuning_grid: ThresholdPoint[];
  recommended_thresholds: RecommendedThresholds;
  roc_curve: ROCCurve | null;
  pr_curve: PRCurve | null;
  model_id?: string;
  run_id?: string;
}

export type PresetKey = 'best_f1' | 'best_f2' | 'best_mcc' | 'default';

export interface PresetInfo {
  key: PresetKey;
  label: string;
  shortDesc: string;
  icon: string;
  badgeColor: string;
}
