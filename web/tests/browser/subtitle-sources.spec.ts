import { expect, test } from '@playwright/test';
import { openInbox, reset } from './helpers';

const PAYLOAD = {
  stem: 'x',
  embedded: [
    {
      index: 2,
      title: 'English',
      language: 'eng',
      codec: 'ass',
      role: 'translation',
      overlap: 0.2,
      lines: 310,
      status: 'used',
      why: 'repair reference',
    },
    {
      index: 3,
      title: 'English (Dub)',
      language: 'eng',
      codec: 'ass',
      role: 'dub',
      overlap: 0.8,
      lines: 402,
      status: 'not used',
      why: 'dub captions: read for names and speakers only, never for the words (#479, #630)',
    },
  ],
  embedded_error: null,
  bazarr: {
    configured: true,
    found: true,
    subtitles: [
      {
        language: 'English',
        code: 'en',
        forced: false,
        hi: true,
        file: 'ep.en.hi.srt',
        status: 'not used',
        why: 'external dub captions: never read (#479)',
      },
    ],
    missing: ['Spanish'],
  },
};

test.beforeEach(async ({ request }) => reset(request));

test('subtitle sources: loads only when opened and marks dub captions not used (#479)', async ({ page }) => {
  let calls = 0;
  await page.route('**/api/episode/subtitles?*', (route) => {
    calls += 1;
    return route.fulfill({ json: PAYLOAD });
  });
  await openInbox(page);
  await page.locator('.episode-list .episode').first().click();
  const panel = page.getByTestId('subtitle-sources');
  await expect(panel).toBeVisible();
  expect(calls).toBe(0);
  await panel.locator('summary').click();
  await expect(panel.getByRole('cell', { name: 'English (Dub)' })).toBeVisible();
  const dubRow = panel.getByRole('row', { name: /English \(Dub\)/ });
  await expect(dubRow.getByText('not used')).toBeVisible();
  await expect(panel.getByRole('row', { name: /#2 eng/ }).getByText('used', { exact: true })).toBeVisible();
  await expect(panel.getByRole('cell', { name: 'ep.en.hi.srt' })).toBeVisible();
  await expect(panel.getByText('Bazarr still reports missing: Spanish')).toBeVisible();
  expect(calls).toBe(1);
});

test('subtitle sources: says how to set up Bazarr when it is not configured', async ({ page }) => {
  await page.route('**/api/episode/subtitles?*', (route) =>
    route.fulfill({ json: { ...PAYLOAD, bazarr: { configured: false } } }),
  );
  await openInbox(page);
  await page.locator('.episode-list .episode').first().click();
  const panel = page.getByTestId('subtitle-sources');
  await panel.locator('summary').click();
  await expect(panel.getByText(/Not set up\. Add a Bazarr URL/)).toBeVisible();
});
