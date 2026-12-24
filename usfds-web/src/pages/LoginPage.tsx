import { useState } from 'react';
import type { FormEvent } from 'react';
import { Navigate, useNavigate } from 'react-router-dom';
import { ShieldAlert, LogIn, Eye, EyeOff, Sun, Moon } from 'lucide-react';
import { useAuth } from '@/hooks/useAuth';
import { useTheme } from '@/hooks/useTheme';
import { Button } from '@/components/common/Button';

export function LoginPage() {
	const { isAuthenticated, isLoading, login } = useAuth();
	const { isLight, toggleTheme } = useTheme();
	const navigate = useNavigate();
	const [username, setUsername] = useState('');
	const [password, setPassword] = useState('');
	const [showPassword, setShowPassword] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const [submitting, setSubmitting] = useState(false);

	if (!isLoading && isAuthenticated) {
		return <Navigate to="/projects" replace />;
	}

	const handleSubmit = async (e: FormEvent) => {
		e.preventDefault();
		setError(null);
		setSubmitting(true);
		const res = await login(username.trim(), password);
		setSubmitting(false);
		if (res.ok) {
			navigate('/projects', { replace: true });
		} else {
			setError(res.error || 'Tên đăng nhập hoặc mật khẩu không đúng');
		}
	};

	return (
		<div className="flex-1 min-h-0 w-full relative bg-dark-950 text-slate-100 flex items-center justify-center p-4 overflow-y-auto">
			<button
				type="button"
				onClick={toggleTheme}
				aria-label={isLight ? 'Chuyển sang chế độ tối' : 'Chuyển sang chế độ sáng'}
				title={isLight ? 'Chuyển sang chế độ tối' : 'Chuyển sang chế độ sáng'}
				className="absolute top-4 right-4 p-2 rounded-lg bg-dark-900 hover:bg-dark-800 border border-dark-700 text-slate-400 hover:text-slate-100 transition focus-ring"
			>
				{isLight ? <Moon className="w-4 h-4" aria-hidden="true" /> : <Sun className="w-4 h-4" aria-hidden="true" />}
			</button>

			<div className="w-full max-w-md bg-dark-900 border border-dark-700/80 rounded-xl p-6 shadow-xl">
				<div className="flex items-center gap-3 mb-6">
					<div className="w-10 h-10 rounded-lg bg-brand-500/15 border border-brand-500/30 flex items-center justify-center text-brand-400 shadow-glow-blue">
						<ShieldAlert className="w-6 h-6" aria-hidden="true" />
					</div>
					<div>
						<h1 className="text-lg font-bold tracking-wide font-mono text-slate-100">USFDS</h1>
						<p className="text-xs text-slate-400">Hệ thống phát hiện gian lận tài chính</p>
					</div>
				</div>

				<form onSubmit={handleSubmit} className="space-y-4">
					<div>
						<label htmlFor="login-username" className="block text-xs font-medium text-slate-300 mb-1.5">
							Tên đăng nhập
						</label>
						<input
							id="login-username"
							type="text"
							autoComplete="username"
							value={username}
							onChange={(e) => setUsername(e.target.value)}
							required
							autoFocus
							className="w-full px-3 py-2 bg-dark-950 border border-dark-700 rounded-lg text-sm text-slate-100 placeholder:text-slate-500 focus:border-brand-500 focus-ring"
							placeholder="Nhập tên đăng nhập"
						/>
					</div>

					<div>
						<label htmlFor="login-password" className="block text-xs font-medium text-slate-300 mb-1.5">
							Mật khẩu
						</label>
						<div className="relative">
							<input
								id="login-password"
								type={showPassword ? 'text' : 'password'}
								autoComplete="current-password"
								value={password}
								onChange={(e) => setPassword(e.target.value)}
								required
								className="w-full pl-3 pr-10 py-2 bg-dark-950 border border-dark-700 rounded-lg text-sm text-slate-100 placeholder:text-slate-500 focus:border-brand-500 focus-ring"
								placeholder="Nhập mật khẩu"
							/>
							<button
								type="button"
								onClick={() => setShowPassword((prev) => !prev)}
								aria-pressed={showPassword}
								aria-label={showPassword ? 'Che ký tự đã nhập' : 'Hiển thị rõ ký tự'}
								title={showPassword ? 'Ẩn mật khẩu' : 'Hiện mật khẩu'}
								className="absolute right-2 top-1/2 -translate-y-1/2 p-1 rounded text-slate-400 hover:text-slate-200 focus-ring"
							>
								{showPassword ? <EyeOff className="w-4 h-4" aria-hidden="true" /> : <Eye className="w-4 h-4" aria-hidden="true" />}
							</button>
						</div>
					</div>

					{error && (
						<div role="alert" className="p-2.5 rounded-lg bg-red-500/10 border border-red-500/30 text-xs text-red-400">
							{error}
						</div>
					)}

					<Button
						type="submit"
						variant="primary"
						size="lg"
						isLoading={submitting}
						leftIcon={<LogIn className="w-4 h-4" aria-hidden="true" />}
						className="w-full"
					>
						{submitting ? 'Đang đăng nhập...' : 'Đăng nhập'}
					</Button>
				</form>
			</div>
		</div>
	);
}
