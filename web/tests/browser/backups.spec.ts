import { expect, test } from '@playwright/test';
import { expectNoAxeViolations, openSignedIn, reset } from './helpers';

const one = (name: string, at: number, reason: string, size = 535e6) => ({
  name,
  at,
  version: '0.8.1',
  reason,
  size,
});
const OLD = one('20261221T100000Z', 1797847200, 'update');
const NEW = one('20261222T100000Z', 1797933600, 'daily');

test.beforeEach(async ({ request }) => reset(request));

test('an admin makes a real backup', async ({ page }) => {
  await openSignedIn(page, '#/settings/general');
  const box = page.getByRole('region', { name: 'Backups' });
  await box.getByRole('button', { name: 'Back up now' }).click();
  await expect(box.getByRole('status')).toHaveText('Backup made.');
  await expect(box).toContainText('Last backup:');
});

test('lists what there is, says when the last try failed, and fits a phone', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 800 });
  await page.route('**/api/system/backups', (route) =>
    route.fulfill({ json: { backups: [NEW, OLD], keep: 7, last_error: 'not enough free space' } }),
  );
  await openSignedIn(page, '#/settings/general');
  const box = page.getByRole('region', { name: 'Backups' });
  await expect(box.getByRole('alert')).toContainText('The last backup failed: not enough free space.');
  await expect(box).toContainText('(535 MB)');
  await box.getByText('All backups (2)').click();
  await expect(box.getByRole('listitem').nth(1)).toContainText('Before an update, version 0.8.1');
  await expect(box.getByRole('listitem').nth(1)).toContainText(OLD.name);
  await expectNoAxeViolations(page);
  const sideways = () => document.documentElement.scrollWidth - window.innerWidth;
  expect(await page.evaluate(sideways)).toBeLessThanOrEqual(0);
});

test('a failed backup says why', async ({ page }) => {
  await page.route('**/api/system/backup', (route) =>
    route.fulfill({
      status: 500,
      json: { error: 'the store is damaged', backups: [], keep: 7, last_error: '' },
    }),
  );
  await openSignedIn(page, '#/settings/general');
  const box = page.getByRole('region', { name: 'Backups' });
  await box.getByRole('button', { name: 'Back up now' }).click();
  await expect(box.getByRole('alert')).toContainText('Backup failed: the store is damaged');
});
