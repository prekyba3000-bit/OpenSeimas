-- Corrections entry (§1.6): /api/mps/{id} served a different vote count.
--
-- Found 2026-12-09 by the served-values agreement test (evaluation TST-04)
-- and confirmed on production: for 146 of 150 members, /api/mps/{id} counted
-- every mp_votes row, "did not take part" included, as `vote_count`, while
-- /api/mps, the leaderboard, the search and the profile serve votes cast
-- (Bilotaitė: 5629 against 1420). No page of the site reads /api/mps/{id}; the
-- figure reached only callers of the public API. It is entered because the API
-- is public, and a correction that says so costs nothing.
--
-- LT-COPY: needs native review (both texts below).

INSERT INTO corrections (entity_type, entity_id, description, status, resolution_note, resolved_at)
SELECT
    'other',
    'api-mp-detail-vote-count',
    'Viešojo API adresas /api/mps/{id} lauke vote_count rodė visų Seimo nario '
    'balsavimo įrašų skaičių, įskaitant „nedalyvavo". Narių sąraše, profilyje '
    'ir kituose API adresuose tas pats laukas reiškia balsavimus, kuriuose '
    'narys balsavo „už", „prieš" arba „susilaikė". Pavyzdžiui, vienam nariui '
    'šis adresas rodė 5629, o sąrašas — 1420. Svetainės puslapiai šio adreso '
    'nenaudojo.',
    'resolved',
    'Dabar /api/mps/{id} rodo tą patį skaičių kaip sąrašas ir profilis. '
    'Testas palygina visus API adresus, kuriais pateikiami nario skaičiai.',
    NOW()
WHERE NOT EXISTS (
    SELECT 1 FROM corrections WHERE entity_id = 'api-mp-detail-vote-count'
);
