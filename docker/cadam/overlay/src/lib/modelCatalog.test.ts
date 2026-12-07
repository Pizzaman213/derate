import { test } from 'node:test';
import assert from 'node:assert/strict';
import { modelChoices, modelProblem } from './modelCatalog.ts';

const catalog = {
  models: [{ id: 'served/org/model', context_length: null }, { id: 'other/org/model', context_length: 8192 }],
  defaultModel: 'served/org/model', vision: false,
};
test('saved exact IDs remain selected and unavailable rather than remapped to a served basename', () => {
  const choices = modelChoices(catalog, 'retired/org/model');
  assert.deepEqual(choices.map(({ id, disabled }) => ({ id, disabled: !!disabled })), [
    { id: 'served/org/model', disabled: false },
    { id: 'other/org/model', disabled: false },
    { id: 'retired/org/model', disabled: true },
  ]);
  assert.notEqual(modelProblem(catalog, 'retired/org/model'), null);
  assert.equal(modelProblem(catalog, 'other/org/model'), null);
});
test('empty or unavailable catalogs prevent generation without inventing a default model', () => {
  assert.deepEqual(modelChoices(undefined, ''), []);
  assert.notEqual(modelProblem(undefined, 'served/org/model'), null);
  assert.notEqual(modelProblem({ ...catalog, models: [] }, 'served/org/model'), null);
  assert.notEqual(modelProblem(catalog, ''), null);
});
