import type { StreamdownProps } from 'streamdown';

// CAD previews have owned components; model prose must not initiate image requests.
export const modelTextPolicy = {
  skipHtml: true,
  disallowedElements: ['img', 'picture', 'source', 'video', 'audio', 'iframe', 'object', 'embed', 'svg', 'image'],
} as const satisfies Pick<StreamdownProps, 'skipHtml' | 'disallowedElements'>;
