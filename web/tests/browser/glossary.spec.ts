import { expect, test, type Page } from '@playwright/test';
import { API_KEY, expectNoAxeViolations, reset, signIn } from './helpers';

async function openGlossary(page: Page) {
  await page.goto('/review#/glossary');
  await signIn(page);
  await expect(page.getByRole('region', { name: 'Glossary editor' })).toBeVisible();
  await expect(page.getByLabel('New term')).toBeVisible();
}
const add = async (page: Page, term: string) => {
  await page.getByLabel('New term').fill(term);
  await page.getByRole('button', { name: 'Add term' }).click();
};

test('a 409 version conflict is a red alert, not a green success notice', async ({ page }) => {
  await openGlossary(page);
  await page.route('**/api/glossary', async (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    await route.fulfill({
      status: 409,
      contentType: 'application/json',
      body: JSON.stringify({ error: 'version conflict', version: 'abc' }),
    });
  });
  await add(page, 'Conflicted');
  await expect(page.getByRole('alert')).toContainText(/conflict/i);
  await expect(page.locator('.notice.success')).toHaveCount(0);
});

test('400, 404 and 503 answers read as plain sentences', async ({ page }) => {
  await openGlossary(page);
  const cases: Array<[number, object, RegExp]> = [
    [503, { error: 'glossary busy' }, /Glossary busy; try again\./],
    [400, { error: 'term already exists' }, /Invalid request: term already exists/],
    [404, { error: 'no such glossary' }, /Unknown show: no such glossary/],
  ];
  for (const [status, body, expected] of cases) {
    await page.route('**/api/glossary', async (route) => {
      if (route.request().method() !== 'POST') return route.continue();
      await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
    });
    await add(page, `Case${status}`);
    await expect(page.getByRole('alert')).toContainText(expected);
    await page.unroute('**/api/glossary');
  }
});

test('submitting twice in one tick sends one request', async ({ page }) => {
  await openGlossary(page);
  let posts = 0;
  await page.route('**/api/glossary', async (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    posts++;
    await new Promise((resolve) => setTimeout(resolve, 300));
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, version: 'v', reapply_hint: true }),
    });
  });
  await page.getByLabel('New term').fill('Twice');
  await page.evaluate(() => {
    const form = document.querySelector('.glossary-add') as HTMLFormElement;
    form.requestSubmit();
    form.requestSubmit();
  });
  await expect(page.locator('.notice.success').first()).toBeVisible();
  expect(posts).toBe(1);
});

test('deleting a term leaves focus on the search field, not on the page body', async ({ page }) => {
  await openGlossary(page);
  const term = `FocusProbe${Date.now()}`;
  await add(page, term);
  await expect(page.getByRole('cell', { name: new RegExp(`^${term}`) })).toBeVisible();
  page.once('dialog', (d) => void d.accept());
  await page
    .getByRole('row', { name: new RegExp(term) })
    .getByRole('button', { name: 'Delete' })
    .click();
  await expect(page.getByRole('cell', { name: new RegExp(`^${term}`) })).toHaveCount(0);
  await expect(page.getByLabel('Search terms')).toBeFocused();
});

test('leaving the glossary with unsaved text asks first; declining stays put', async ({ page }) => {
  await openGlossary(page);
  await page.getByLabel('New term').fill('Half typed');
  const toDashboard = async () => {
    // On a phone the drawer closes after every choice, so open it again before each click.
    if (await page.getByRole('button', { name: 'Toggle navigation' }).isVisible())
      await page.getByRole('button', { name: 'Toggle navigation' }).click();
    await page
      .getByRole('navigation', { name: 'Primary navigation' })
      .getByRole('button', { name: 'Dashboard' })
      .click();
  };
  const messages: string[] = [];
  page.once('dialog', (d) => {
    messages.push(d.message());
    void d.dismiss();
  });
  await toDashboard();
  await expect.poll(() => messages.length).toBe(1);
  expect(messages[0]).toMatch(/glossary/i);
  expect(new URL(page.url()).hash).toBe('#/glossary');
  await expect(page.getByLabel('New term')).toHaveValue('Half typed');

  page.once('dialog', (d) => void d.accept());
  await toDashboard();
  await expect(page.getByRole('heading', { name: 'Pipeline status' })).toBeVisible();
  expect(new URL(page.url()).hash).toBe('#/dashboard');
});

test('an untouched glossary never asks before leaving', async ({ page }) => {
  await openGlossary(page);
  let asked = false;
  page.on('dialog', (d) => {
    asked = true;
    void d.dismiss();
  });
  if (await page.getByRole('button', { name: 'Toggle navigation' }).isVisible())
    await page.getByRole('button', { name: 'Toggle navigation' }).click();
  await page
    .getByRole('navigation', { name: 'Primary navigation' })
    .getByRole('button', { name: 'Dashboard' })
    .click();
  await expect(page.getByRole('heading', { name: 'Pipeline status' })).toBeVisible();
  expect(asked).toBe(false);
});

// --- the editor against the real server: list, add, edit, delete with confirm --------------------------------

const row = (page: Page, term: string) => page.getByRole('row', { name: new RegExp(term) });

test.describe('glossary editor on the fixture server', () => {
  test.beforeEach(async ({ request }) => reset(request));

  test('lists the deployed shows and the three sections', async ({ page }) => {
    await openGlossary(page);
    const options = await page.getByLabel('Show', { exact: true }).locator('option').allTextContents();
    expect(options).toEqual(['Neon Harbor', 'Paper Moon']);
    for (const tab of ['Names', 'Phrases', 'Hard fixes'])
      await expect(page.getByRole('button', { name: tab, exact: true })).toBeVisible();
    await expect(page.getByText('No terms match.')).toBeVisible();
  });

  test('adds a name, edits it, and the saved list shows each change', async ({ page }) => {
    await openGlossary(page);
    await add(page, 'Nami');
    await expect(page.locator('.notice.success').first()).toContainText(/Saved/);
    await expect(row(page, 'Nami')).toBeVisible();

    await row(page, 'Nami').getByRole('button', { name: 'Edit' }).click();
    await page.getByLabel('Term', { exact: true }).fill('Nami-swan');
    await page.getByRole('button', { name: 'Save', exact: true }).click();
    await expect(row(page, 'Nami-swan')).toBeVisible();
    await expect(page.getByRole('cell', { name: /^Nami-swan/ })).toHaveCount(1);
    await expect(page.getByRole('cell', { name: /^Nami(?!-swan)/ })).toHaveCount(0);
  });

  test('adds and edits a hard fix, which stays a literal replacement', async ({ page }) => {
    await openGlossary(page);
    await page.getByRole('button', { name: 'Hard fixes' }).click();
    await page.getByLabel('New term').fill('acdc band');
    await page.locator('#glossary-new-value').fill('AC\\DC');
    await page.getByRole('button', { name: 'Add term' }).click();
    await expect(row(page, 'acdc band')).toContainText('AC\\DC');

    await row(page, 'acdc band').getByRole('button', { name: 'Edit' }).click();
    await page.locator('#glossary-edit-0').fill('AC/DC');
    await page.getByRole('button', { name: 'Save', exact: true }).click();
    await expect(row(page, 'acdc band')).toContainText('AC/DC');
  });

  test('delete asks first: declining keeps the term, accepting removes it', async ({ page }) => {
    await openGlossary(page);
    await add(page, 'Sanji');
    await expect(row(page, 'Sanji')).toBeVisible();

    let message = '';
    page.once('dialog', (d) => {
      message = d.message();
      void d.dismiss();
    });
    await row(page, 'Sanji').getByRole('button', { name: 'Delete' }).click();
    await expect.poll(() => message).toMatch(/Delete "Sanji"/);
    await expect(row(page, 'Sanji')).toBeVisible();

    page.once('dialog', (d) => void d.accept());
    await row(page, 'Sanji').getByRole('button', { name: 'Delete' }).click();
    await expect(row(page, 'Sanji')).toHaveCount(0);
  });

  test('a duplicate term is refused by the server and read as an invalid request', async ({ page }) => {
    await openGlossary(page);
    await add(page, 'Zoro');
    await expect(row(page, 'Zoro')).toBeVisible();
    await add(page, 'Zoro');
    await expect(page.getByRole('alert')).toContainText(/Invalid request: term already exists/);
  });

  test('the glossary editor has no accessibility violations', async ({ page }) => {
    await openGlossary(page);
    await add(page, 'Usopp');
    await expect(row(page, 'Usopp')).toBeVisible();
    await expectNoAxeViolations(page);
  });
});

// --- the form survives a refused save, focus never drops to the page body, odd files still render ------------

test.describe('glossary form keeps the operator in place', () => {
  test.beforeEach(async ({ request }) => reset(request));

  test('a 409 keeps the typed text and keeps focus inside the editor', async ({ page }) => {
    await openGlossary(page);
    await page.route('**/api/glossary', (route) =>
      route.request().method() === 'POST'
        ? route.fulfill({
            status: 409,
            contentType: 'application/json',
            body: JSON.stringify({ error: 'version conflict', version: 'abc' }),
          })
        : route.continue(),
    );
    await add(page, 'Nami');
    await expect(page.getByRole('alert')).toContainText(/conflict/i);
    await expect(page.getByLabel('New term')).toHaveValue('Nami');
    const focusInEditor = await page.evaluate(
      () => !!document.activeElement?.closest('[aria-label="Glossary editor"]'),
    );
    expect(focusInEditor, 'focus must not fall back to <body>').toBe(true);
  });

  test('after a successful add, focus returns to the New term field, emptied for the next one', async ({
    page,
  }) => {
    await openGlossary(page);
    await add(page, 'Brook');
    await expect(row(page, 'Brook')).toBeVisible();
    await expect(page.getByLabel('New term')).toBeFocused();
    await expect(page.getByLabel('New term')).toHaveValue('');
    await page.keyboard.type('Franky');
    await page.keyboard.press('Enter');
    await expect(row(page, 'Franky')).toBeVisible();
  });

  test('a file with a repeated name still renders every row and raises no page error', async ({ page }) => {
    const errors: string[] = [];
    page.on('pageerror', (e) => errors.push(e.message));
    await page.route(/\/api\/glossary\?show=/, (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          show: 'Neon Harbor',
          version: 'v',
          names: ['Luffy', 'Luffy', 'Zoro'],
          phrases: [],
          hard_fixes: {},
        }),
      }),
    );
    await openGlossary(page);
    await expect(page.getByRole('cell', { name: 'Luffy', exact: true })).toHaveCount(2);
    await expect(page.getByRole('cell', { name: 'Zoro', exact: true })).toHaveCount(1);
    expect(errors).toEqual([]);
  });
});

test('an admin tests and saves the wiki override, and the page shows the saved value', async ({ page }) => {
  let wiki = '';
  let posted: Record<string, unknown> | null = null;
  const detail = () => ({ show: 'Neon Harbor', version: 'v1', names: [], phrases: [], hard_fixes: {}, wiki });
  await page.route(/\/api\/glossary\?show=/, (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(detail()) }),
  );
  await page.route('**/api/glossary/wiki-test', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        ok: true,
        api: 'https://yugioh.fandom.com/api.php',
        sitename: 'Yu-Gi-Oh! Wiki',
      }),
    }),
  );
  await page.route('**/api/glossary', async (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    posted = route.request().postDataJSON();
    wiki = String(posted?.wiki ?? '');
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ ok: true, version: 'v2', reapply_hint: true }),
    });
  });
  await openGlossary(page);
  const field = page.getByLabel('Wiki', { exact: true });
  await expect(field).toHaveValue('');
  await expect(
    page.getByText('Fandom or MediaWiki site URL, e.g. https://yugioh.fandom.com. Empty = auto-detect.'),
  ).toBeVisible();
  await field.fill('https://yugioh.fandom.com');
  await page.getByRole('button', { name: 'Test wiki' }).click();
  await expect(page.getByText('Yu-Gi-Oh! Wiki')).toBeVisible();
  await page.getByLabel('New term').fill('Half typed');
  await page.getByRole('button', { name: 'Save wiki' }).click();
  await expect(page.locator('.notice.success').first()).toBeVisible();
  expect(posted).toEqual({ show: 'Neon Harbor', expected_version: 'v1', wiki: 'https://yugioh.fandom.com' });
  await expect(field).toHaveValue('https://yugioh.fandom.com');
  await expect(page.getByLabel('New term')).toHaveValue('Half typed'); // a wiki save keeps the term form
});

test('an admin finds wikis, sees the wrong one in use, and switches', async ({ page }) => {
  let wiki = 'https://harbor.fandom.com';
  const posted: Record<string, unknown>[] = [];
  const row = (sub: string, sitename: string, articles: number, match: string, linked = false) => ({
    api: `https://${sub}.fandom.com/api.php`,
    site: `https://${sub}.fandom.com/wiki/Main_Page`,
    sitename,
    articles,
    match,
    linked,
  });
  await page.route(/\/api\/glossary\?show=/, (route) => {
    const show = new URL(route.request().url()).searchParams.get('show');
    return route.fulfill({ json: { show, version: 'v1', names: [], phrases: [], hard_fixes: {}, wiki } });
  });
  await page.route('**/api/glossary/wiki-find', (route) =>
    route.fulfill({
      json: {
        ok: true,
        show: route.request().postDataJSON().show,
        saved: true,
        in_use: 'https://harbor.fandom.com/api.php',
        unreachable: null,
        candidates: [
          row('harbor', 'Boats Wiki', 4418, ''),
          row('neonharbor', 'Neon Harbor Wiki', 229, 'exact', true),
        ],
      },
    }),
  );
  await page.route('**/api/glossary', async (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    posted.push(route.request().postDataJSON());
    wiki = String(posted[0].wiki);
    await route.fulfill({ json: { ok: true, version: 'v2', reapply_hint: true } });
  });
  await openGlossary(page);
  await page.getByRole('button', { name: 'Find wikis' }).click();
  const list = page.getByRole('region', { name: 'Wikis found' });
  const wrong = list.getByRole('listitem').filter({ hasText: 'Boats Wiki' });
  await expect(wrong).toContainText('In use (saved)');
  await expect(wrong).toContainText('does not match the show');
  const right = list.getByRole('listitem').filter({ hasText: 'Neon Harbor Wiki' });
  await expect(right).toContainText('229 articles. Listed for this show on Wikidata.');
  await expect(right.getByRole('link')).toHaveAttribute(
    'href',
    'https://neonharbor.fandom.com/wiki/Main_Page',
  );
  await right.getByRole('button', { name: 'Use Neon Harbor Wiki' }).click();
  await expect(right).toContainText('In use (saved)');
  await expect(wrong.getByRole('button', { name: 'Use Boats Wiki' })).toBeVisible();
  expect(posted).toEqual([
    { show: 'Neon Harbor', expected_version: 'v1', wiki: 'https://neonharbor.fandom.com' },
  ]);
  await expect(page.getByLabel('Wiki', { exact: true })).toHaveValue('https://neonharbor.fandom.com');
  await page.getByLabel('Show', { exact: true }).selectOption('Paper Moon'); // another show must not inherit the list
  await expect(list).toHaveCount(0);
});

test('a non-admin sees the wiki as text with no Test or Save', async ({ page, request }) => {
  await reset(request);
  const made = await request.post('/api/users', {
    headers: { 'X-Api-Key': API_KEY },
    data: { username: 'viewer', password: 'viewer password!', role: 'user' },
  });
  expect([201, 409]).toContain(made.status());
  await page.goto('/review#/glossary');
  await signIn(page, 'viewer', 'viewer password!');
  await expect(page.getByLabel('New term')).toBeVisible();
  await expect(page.getByText('Wiki', { exact: true })).toBeVisible();
  await expect(page.getByRole('textbox', { name: 'Wiki', exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Test wiki' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Save wiki' })).toHaveCount(0);
});

// --- the flagged terms: the CLI's queue, decided from the page --------------------------------------------

test.describe('glossary flagged terms', () => {
  test.beforeEach(async ({ request }) => reset(request));

  const queueTab = (page: Page) => page.getByRole('button', { name: 'Flagged terms', exact: true });
  const card = (page: Page, term: string) => page.locator('.review-card').filter({ hasText: term });

  test('the tab carries the backlog count and each card carries reason and evidence', async ({ page }) => {
    await openGlossary(page);
    await expect(queueTab(page)).toContainText('4');
    await queueTab(page).click();

    await expect(page.getByRole('region', { name: 'Flagged terms' })).toBeVisible();
    await expect(page.getByLabel('New term')).toHaveCount(0, 'the term form belongs to the editing tabs');
    await expect(page.getByText('4 of 4 flagged entries shown.')).toBeVisible();

    const usop = card(page, 'Usop');
    await expect(usop).toContainText('→');
    await expect(usop).toContainText('Usopp');
    await expect(usop).toContainText('respelling-needs-review');
    await expect(usop).toContainText('9×');
    await expect(usop).toContainText('3×');
    await expect(usop).toContainText('Usop, wait!');
    await expect(usop).toContainText(/rewrites every occurrence/i);

    // a bare-string verifier entry still renders, with only its reason
    await expect(card(page, 'Dwarfs')).toContainText('low-confidence');
  });

  test('accepting a respelling writes the hard fix and shrinks the queue', async ({ page }) => {
    await openGlossary(page);
    await queueTab(page).click();
    await card(page, 'Usop').getByRole('button', { name: 'Accept fix' }).click();

    await expect(page.locator('.notice.success').first()).toContainText(/Accepted “Usop”/);
    await expect(card(page, 'Usop')).toHaveCount(0);
    await expect(queueTab(page)).toContainText('3');

    await page.getByRole('button', { name: 'Hard fixes', exact: true }).click();
    await expect(row(page, 'Usop')).toContainText('Usopp');
  });

  test('rejecting records the spelling as known and leaves the queue', async ({ page }) => {
    await openGlossary(page);
    await queueTab(page).click();
    await card(page, 'Straw').getByRole('button', { name: 'Reject' }).click();

    await expect(page.locator('.notice.success').first()).toContainText(/“Straw” will not be proposed again/);
    await expect(card(page, 'Straw')).toHaveCount(0);
    await expect(queueTab(page)).toContainText('3');
  });

  test('an entry with no canonical offers only "Keep as correct"', async ({ page }) => {
    await openGlossary(page);
    await queueTab(page).click();
    const dwarfs = card(page, 'Dwarfs');
    await expect(dwarfs).toContainText('(no canonical)');
    await expect(dwarfs.getByRole('button')).toHaveCount(1);
    await expect(dwarfs.getByRole('button', { name: 'Keep as correct' })).toBeVisible();
  });

  test('the flagged terms have no accessibility violations', async ({ page }) => {
    await openGlossary(page);
    await queueTab(page).click();
    await expect(card(page, 'Usop')).toBeVisible();
    await expectNoAxeViolations(page);
  });
});

test.describe('unanchored repair', () => {
  test('offers the per-show switch and sends the boolean set op', async ({ page }) => {
    await openGlossary(page);
    const banner = page
      .locator('.notice.info-notice')
      .filter({ hasText: 'no English subtitle to anchor repair' });
    await expect(banner).toBeVisible();
    await expect(banner).toContainText('1 episode has');

    let body: Record<string, unknown> | null = null;
    await page.route('**/api/glossary', async (route) => {
      if (route.request().method() !== 'POST') return route.continue();
      body = route.request().postDataJSON() as Record<string, unknown>;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ ok: true, version: 'v2', reapply_hint: true }),
      });
    });

    await banner.getByRole('button', { name: 'Enable unanchored repair' }).click();
    await expect(page.locator('.notice.success').first()).toContainText('Unanchored repair is on');
    expect(body).toMatchObject({ op: 'set', key: 'unanchored_repair', value: true, show: 'Neon Harbor' });
  });

  test('the banner has no accessibility violations', async ({ page }) => {
    await openGlossary(page);
    await expect(page.locator('.notice.info-notice')).toBeVisible();
    await expectNoAxeViolations(page);
  });
});

// --- #450 show-level approval against the real server ----------------------------------------------
test.describe('glossary approval', () => {
  test.beforeEach(async ({ request }) => {
    await reset(request);
    const res = await request.post('/__test/approval', { headers: { 'X-Api-Key': API_KEY } });
    expect(res.ok()).toBe(true);
  });

  const openPaperMoon = async (page: Page) => {
    await openGlossary(page);
    await page.getByLabel('Show', { exact: true }).selectOption({ label: 'Paper Moon — needs approval' });
    await expect(page.locator('.approval-needed')).toBeVisible();
  };

  test('marks the show, tags each name with its source, and approves it', async ({ page }) => {
    await openPaperMoon(page);
    await expect(page.locator('.approval-needed')).toContainText('This glossary needs your approval.');
    await expect(page.locator('.approval-needed')).toContainText('came from) and the 1 proposed entry');
    await expect(page.locator('.source-tag', { hasText: 'wiki' }).first()).toBeVisible();

    let asked = '';
    page.once('dialog', (d) => {
      asked = d.message();
      void d.accept();
    });
    await page.getByRole('button', { name: 'Approve glossary' }).click();
    await expect(page.locator('.notice.success').first()).toContainText(
      'Approved. 1 proposed entry accepted.',
    );
    expect(asked).toContain('accepts the 1 proposed entry');
    await expect(page.locator('.approval-done')).toContainText(/Approved by \S+ on \d{4}-/);
    await expect(page.locator('.approval-needed')).toHaveCount(0);
  });

  test('the page never scrolls sideways with the source tags shown', async ({ page }) => {
    await openPaperMoon(page);
    for (const tab of ['Names', 'Hard fixes']) {
      await page.getByRole('button', { name: tab }).first().click();
      const spill = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
      expect(spill, tab).toBeLessThanOrEqual(0);
    }
  });

  test('withdraw puts the show back on hold', async ({ page }) => {
    await openPaperMoon(page);
    page.once('dialog', (d) => void d.accept());
    await page.getByRole('button', { name: 'Approve glossary' }).click();
    await expect(page.locator('.approval-done')).toBeVisible();
    page.once('dialog', (d) => void d.accept());
    await page.getByRole('button', { name: 'Withdraw approval' }).click();
    await expect(page.locator('.approval-needed')).toBeVisible();
  });

  test('the approval banner has no accessibility violations', async ({ page }) => {
    await openPaperMoon(page);
    await expectNoAxeViolations(page);
  });
});

test.describe('new glossary from the wiki', () => {
  const row = (heard: string, means: string, times: number) => ({ heard, means, times, confirmed: 2 });
  const entries = [
    {
      name: 'Misa Amara',
      kind: 'character',
      wiki_page: 'Misa Amara',
      used: 454,
      episodes: 26,
      short_names: ['Misa'],
      also_called: ['Second Vessa'],
      misheard_as: [row('Nisa', 'Misa', 2), row('Meesa', 'Misa', 9)],
    },
    { name: 'Tessaly', kind: 'place', wiki_page: 'Port Tessaly', used: 1, episodes: 1 },
    { name: 'Gehhen', kind: 'undecided', used: 7, episodes: 2 },
  ];

  async function withDraft(page: Page, extra: object = {}) {
    const decisions: Record<string, string> = {};
    const posted: Record<string, unknown>[] = [];
    let approved: object | undefined;
    const answer = () => ({
      draft: true,
      show: 'Neon Harbor',
      version: `v${posted.length}`,
      wiki: 'https://neon.fandom.com/api.php',
      episodes: 26,
      entries,
      decisions,
      left: {
        names: decisions.gehhen ? 0 : 1,
        misheard: ['nisa > misa', 'meesa > misa'].filter((k) => !decisions[k]).length,
      },
      ...(approved ? { approved, in_use: true } : {}),
      ...extra,
    });
    await page.route(/\/api\/glossary\/draft/, (route) => {
      if (route.request().method() === 'POST') {
        const body = route.request().postDataJSON();
        posted.push(body);
        for (const key of body.decide ?? []) {
          if (body.keep === null) delete decisions[key];
          else decisions[key] = body.keep ? 'keep' : 'drop';
        }
        if ('approve' in body)
          approved = body.approve ? { at: '2026-12-22T00:00:00+00:00', by: 'sam' } : undefined;
      }
      return route.fulfill({ json: answer() });
    });
    await openGlossary(page);
    await page.getByRole('button', { name: 'Open new glossary' }).click();
    return posted;
  }

  test('shows what each entry is, and takes the answers', async ({ page }) => {
    const posted = await withDraft(page);
    const view = page.getByRole('region', { name: 'New glossary' });
    await expect(page.getByLabel('New term')).toHaveCount(0); // the glossary in use steps aside
    const misa = view.getByRole('listitem').filter({ has: page.getByRole('link', { name: 'Misa Amara' }) });
    await expect(misa).toContainText('Misa, Second Vessa');
    await expect(misa).toContainText('454 times in 26 episodes');
    await expect(misa.getByRole('link')).toHaveAttribute('href', 'https://neon.fandom.com/wiki/Misa_Amara');

    const word = view.getByRole('group', { name: 'Gehhen' });
    await word.getByRole('button', { name: 'Keep' }).click();
    await expect(word.getByRole('button', { name: 'Keep' })).toHaveAttribute('aria-pressed', 'true');
    await view.getByRole('group', { name: 'Nisa to Misa' }).getByRole('button', { name: 'Drop' }).click();
    await expect(view.getByText('1 not answered', { exact: false })).toBeVisible();
    await word.getByRole('button', { name: 'Keep' }).click(); // pressing an answer again takes it back
    await expect(word.getByRole('button', { name: 'Keep' })).toHaveAttribute('aria-pressed', 'false');
    await view.getByRole('button', { name: 'Drop Misa Amara' }).click();
    await expect(view.getByRole('button', { name: 'Put back Misa Amara' })).toBeVisible();
    expect(posted.map((p) => [p.decide, p.keep, p.expected_version])).toEqual([
      [['gehhen'], true, 'v0'],
      [['nisa > misa'], false, 'v1'],
      [['gehhen'], null, 'v2'],
      [['misa amara'], false, 'v3'],
    ]);
    await page.getByRole('button', { name: 'Back to the glossary in use' }).click();
    await expect(page.getByLabel('New term')).toBeVisible();
  });

  test('says what a show without a wiki was built from, and links nowhere', async ({ page }) => {
    await withDraft(page, { wiki: null });
    const view = page.getByRole('region', { name: 'New glossary' });
    await expect(
      view.getByText("Built from AniList's cast (no wiki was found)", { exact: false }),
    ).toBeVisible();
    await expect(view.getByRole('heading', { name: 'Names to check (1)' })).toBeVisible();
    await expect(view.getByText('Misa Amara')).toBeVisible();
    await expect(view.getByRole('link')).toHaveCount(0);
  });

  test('keeps the remaining mishearings at once, filters, and is approved', async ({ page }) => {
    const posted = await withDraft(page);
    const view = page.getByRole('region', { name: 'New glossary' });
    await view.getByRole('button', { name: 'Keep the other 2' }).click();
    await expect(view.getByRole('button', { name: /Keep the other/ })).toHaveCount(0);
    expect(posted[0].decide).toEqual(['meesa > misa', 'nisa > misa']);
    await view.getByLabel('Filter the new glossary').fill('tess');
    await expect(view.getByRole('link', { name: 'Tessaly' })).toBeVisible();
    await expect(view.getByRole('link', { name: 'Misa Amara' })).toHaveCount(0);
    await view.getByRole('button', { name: 'Approve new glossary' }).click();
    await expect(view.getByText('Approved by sam on 2026-12-22.')).toBeVisible();
    await view.getByRole('button', { name: 'Withdraw approval' }).click();
    await expect(view.getByRole('button', { name: 'Approve new glossary' })).toBeVisible();
  });

  test('says when the new glossary is in use, and offers changes for approval', async ({ page }) => {
    const approved = { at: '2026-12-22T00:00:00+00:00', by: 'sam' };
    await withDraft(page, { approved, in_use: true, changed: true });
    const view = page.getByRole('region', { name: 'New glossary' });
    await expect(view.getByText('It is in use.', { exact: false })).toBeVisible();
    await expect(view.getByRole('button', { name: 'Approve changes' })).toBeVisible();
    await view.getByRole('button', { name: 'Back to the old glossary' }).click();
    await expect(page.getByText('This show uses its new glossary', { exact: false })).toBeVisible();
  });

  test('says when the wiki is probably the wrong one', async ({ page }) => {
    await withDraft(page, { better_wiki: 'https://neonharbor.fandom.com/api.php' });
    await expect(page.getByRole('alert')).toContainText('A better match is https://neonharbor.fandom.com.');
  });

  test('fits the screen and has no accessibility violations', async ({ page }) => {
    await withDraft(page);
    const sideways = () => document.documentElement.scrollWidth - document.documentElement.clientWidth;
    expect(await page.evaluate(sideways)).toBe(0);
    await expectNoAxeViolations(page);
  });
});
