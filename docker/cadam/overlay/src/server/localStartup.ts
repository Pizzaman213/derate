import { definePlugin } from 'nitro';
import { validateLocalConfiguration } from './localAuth.ts';
import { initializeLocalStorage } from './localRoutes.ts';

export default definePlugin(() => {
  // Nitro replaces this build-time flag; it is not an operator-controlled bypass.
  if ((import.meta as ImportMeta & { prerender?: boolean }).prerender) return;
  validateLocalConfiguration();
  initializeLocalStorage();
});
