import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ConfirmDialog } from './ConfirmDialog';

describe('ConfirmDialog', () => {
	it('test_confirm_dialog_has_dialog_aria_closes_on_escape_and_confirms', () => {
		const onConfirm = vi.fn();
		const onCancel = vi.fn();

		render(
			<ConfirmDialog
				isOpen
				title="Xóa báo cáo"
				description="Bạn có chắc muốn xóa báo cáo này?"
				confirmLabel="Xác nhận xóa"
				onConfirm={onConfirm}
				onCancel={onCancel}
			/>
		);

		const dialog = screen.getByRole('dialog');
		expect(dialog).toHaveAttribute('aria-modal', 'true');
		expect(screen.getByText('Xóa báo cáo')).toBeInTheDocument();

		fireEvent.keyDown(window, { key: 'Escape' });
		expect(onCancel).toHaveBeenCalledTimes(1);

		fireEvent.click(screen.getByRole('button', { name: 'Xác nhận xóa' }));
		expect(onConfirm).toHaveBeenCalledTimes(1);
	});
});
