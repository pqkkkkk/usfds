export type CustomChartType = 'KPI' | 'BAR' | 'LINE' | 'PIE' | 'TABLE';
export type CustomTimeGrain = 'day' | 'week' | 'month';
export type CustomFilterOp = 'eq' | 'in' | 'not_in';
export type CustomValueFormat = 'text' | 'count' | 'currency' | 'rate' | 'score';

export interface CustomReportFilter {
	dimension: string;
	op: CustomFilterOp;
	values: string[];
}

export interface CustomReportSpec {
	spec_version?: number;
	measures: string[];
	dimensions: string[];
	time_grain: CustomTimeGrain;
	filters: CustomReportFilter[];
	sort?: { key: string; direction: 'asc' | 'desc' };
	limit: number;
	chart_type: CustomChartType;
}

export interface CustomCatalogOption {
	value: string;
	label: string;
}

export interface CustomCatalogMeasure {
	key: string;
	label: string;
	format: Exclude<CustomValueFormat, 'text'>;
	description: string;
	requires_label: boolean;
	has_sample_size: boolean;
}

export interface CustomCatalogDimension {
	key: string;
	label: string;
	description: string;
	kind: 'category' | 'time';
	high_cardinality: boolean;
	options: CustomCatalogOption[] | null;
}

export interface CustomReportLimits {
	max_measures: number;
	max_dimensions: number;
	max_filters: number;
	max_filter_values: number;
	default_row_limit: number;
	max_row_limit: number;
	max_high_cardinality_row_limit: number;
	small_sample_threshold: number;
}

export interface CustomReportCatalog {
	spec_version: number;
	measures: CustomCatalogMeasure[];
	dimensions: CustomCatalogDimension[];
	chart_types: CustomChartType[];
	time_grains: CustomTimeGrain[];
	filter_ops: CustomFilterOp[];
	limits: CustomReportLimits;
}

export interface CustomReportColumn {
	key: string;
	label: string;
	kind: 'dimension' | 'measure';
	format: CustomValueFormat;
}

export type CustomReportRow = Record<string, string | number | boolean | null> & { is_small_sample: boolean };

export interface CustomReportResult {
	columns: CustomReportColumn[];
	rows: CustomReportRow[];
	truncated: boolean;
	row_limit: number;
	label_source: string;
	generated_at: string;
}

export interface SavedCustomReport {
	custom_report_id: string;
	project_id: string;
	owner_id: string;
	name: string;
	description: string;
	spec: CustomReportSpec;
	spec_version: number;
	created_at: string;
	updated_at: string;
}

export interface SaveCustomReportInput {
	name: string;
	description?: string;
	spec: CustomReportSpec;
}
