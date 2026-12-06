import '@testing-library/jest-dom/vitest';
import { cleanup } from '@testing-library/react';
import { afterAll, afterEach, beforeAll } from 'vitest';
import { server } from './server';

beforeAll(() => {
	const patchBlobStream = (ctor: typeof Blob | undefined) => {
		if (ctor && typeof ctor.prototype.stream !== 'function') {
			ctor.prototype.stream = function stream(this: Blob) {
				const blob = this;
				return new ReadableStream({
					async start(controller) {
						try {
							const buf = await blob.arrayBuffer();
							if (buf.byteLength > 0) {
								controller.enqueue(new Uint8Array(buf));
							}
							controller.close();
						} catch (err) {
							controller.error(err);
						}
					},
				});
			};
		}
	};
	patchBlobStream(typeof Blob !== 'undefined' ? Blob : undefined);
	patchBlobStream(typeof window !== 'undefined' ? window.Blob : undefined);
	server.listen({ onUnhandledRequest: 'error' });
});

afterEach(() => {
	cleanup();
	server.resetHandlers();
	window.localStorage.clear();
});

afterAll(() => {
	server.close();
});
