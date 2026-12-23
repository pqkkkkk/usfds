import { screen, fireEvent } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { renderWithProviders } from '@/test/renderWithProviders';
import { Topbar } from './Topbar';
import { OmnisearchModal } from './OmnisearchModal';
import { useState } from 'react';

/** Covers ISS-005: project menu copy is Vietnamese only. */
describe('Topbar', () => {
	it('test_topbar_project_menu_labels_are_vietnamese', () => {
		renderWithProviders(
			<Topbar
				projects={[]}
				currentProject={null}
				onSelectProject={vi.fn()}
				onCreateProjectClick={vi.fn()}
				onManageProjectsClick={vi.fn()}
				onOpenOmnisearch={vi.fn()}
			/>
		);

		fireEvent.click(screen.getByRole('button', { name: 'Chọn dự án' }));

		expect(screen.getByText('Dự án')).toBeInTheDocument();
		expect(screen.getByText('Chưa chọn dự án')).toBeInTheDocument();
	});

	it('test_topbar_removes_dead_bell_button_and_exposes_omnisearch_trigger', () => {
		const onOpenOmnisearch = vi.fn();
		renderWithProviders(
			<Topbar
				projects={[]}
				currentProject={null}
				onSelectProject={vi.fn()}
				onCreateProjectClick={vi.fn()}
				onManageProjectsClick={vi.fn()}
				onOpenOmnisearch={onOpenOmnisearch}
			/>
		);

		expect(screen.queryByRole('button', { name: /thông báo/i })).not.toBeInTheDocument();
		fireEvent.click(screen.getByRole('button', { name: /Mở tìm kiếm nhanh mô-đun/i }));
		expect(onOpenOmnisearch).toHaveBeenCalledTimes(1);
	});

	it('test_omnisearch_closes_on_escape_and_lists_all_modules', () => {
		function Harness() {
			const [open, setOpen] = useState(true);
			return (
				<OmnisearchModal
					isOpen={open}
					onClose={() => setOpen(false)}
					onNavigateModule={vi.fn()}
				/>
			);
		}

		renderWithProviders(<Harness />);

		expect(screen.getByRole('dialog', { name: 'Tìm kiếm nhanh' })).toBeInTheDocument();
		expect(screen.getByText(/Quản lý đặc trưng/i)).toBeInTheDocument();
		expect(screen.getByText(/Cài đặt dự án/i)).toBeInTheDocument();

		fireEvent.keyDown(window, { key: 'Escape' });
		expect(screen.queryByRole('dialog', { name: 'Tìm kiếm nhanh' })).not.toBeInTheDocument();
	});
});

