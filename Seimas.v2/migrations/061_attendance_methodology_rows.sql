-- Attendance methodology rows, reproducible from migrations (evaluation TST-04).
--
-- Production switched attendance to v2 on 2026-08-26 through a
-- methodology_versions row created with the admin API, never in a migration.
-- hero_engine.effective_attendance_version() reads that table, so every
-- database built from migrations, including every test database, computed
-- attendance under v1: the suite never ran the attendance production serves.
-- Found by the served-values test, which got 50 % (v1) for a member whose v2
-- figure is 75 %.
--
-- The rows are copied verbatim from the published API
-- (/api/trust/methodology/attendance) on 2026-12-09. ON CONFLICT DO NOTHING:
-- production already has both, so this changes nothing there.
INSERT INTO methodology_versions
    (metric_key, version, title_lt, body_lt, announced_at, effective_from)
VALUES
    ('attendance', 1, $mv$Lankomumas: kaip skaičiuojame$mv$,
     $mv$Lankomumas rodo, kokioje dalyje posėdžių dienų Seimo narys realiai balsavo.

Skaičiavimas: dienų, kuriomis narys bent kartą balsavo „už“, „prieš“ arba „susilaikė“, skaičius padalijamas iš visų posėdžių dienų, kuriomis vyko registruoti balsavimai, ir dauginamas iš 100 (apvalinama iki šimtųjų).

Kas laikoma balsavimu: tik teigiamai atpažintas pasirinkimas — „už“, „prieš“ arba „susilaikė“ (didžiosios/mažosios raidės ir diakritiniai ženklai nesvarbūs). Įrašas „nedalyvavo“, tuščia reikšmė ir bet kokia neatpažinta reikšmė laikomi nebalsavus.

Kodėl tai svarbu: Seimo XML šaltinyje nedalyvavusio nario balsas dažnai atkeliauja kaip tuščias laukas, o ne kaip „nedalyvavo“. Ankstesnė metodika tuščią reikšmę klaidingai laikė balsavimu, todėl visų narių lankomumas atrodė 100 %. Nuo 015 migracijos tuščios reikšmės teisingai laikomos nebalsavus.

Ko šis rodiklis nerodo: jis nematuoja dalyvavimo komitetų darbe, kalbėjimo ar pateiktų teisės aktų projektų, o pateisinamų neatvykimo priežasčių (ligos, komandiruotės) šaltinio duomenyse nėra. Todėl žemas lankomumas savaime nėra kaltinimas — tai atspirties taškas klausimui.$mv$,
     NULL, '2026-08-11T09:44:20.356330+00:00'),
    ('attendance', 2, $mv$Dalyvavimas: registracija arba balsavimas per mandato laikotarpį$mv$,
     $mv$Nuo 2026-08-26 dalyvavimas skaičiuojamas pagal du buvimo požymius, o ne pagal vien balsavimą.

Skaičiavimas: posėdžių dienų, kuriomis Seimo narys **užsiregistravo arba balsavo** („už“, „prieš“ ar „susilaikė“), skaičius padalijamas iš posėdžių dienų, patenkančių į jo mandato laikotarpį, ir dauginamas iš 100.

Kodėl keičiame. Ankstesnė versija turėjo tris trūkumus:
1. Vardiklis buvo skaičiuojamas kiekvienam nariui atskirai — pagal dienas, kuriomis jis apskritai figūruoja balsavimų duomenyse. Todėl narys, dalyvavęs 5 posėdžių dienose iš 93, buvo rodomas kaip 100 % lankantis ir aplenkdavo kolegą, dalyvavusį 66 dienas.
2. Buvimas buvo nustatomas tik pagal balsavimą, todėl posėdyje dalyvavęs, bet nė karto nebalsavęs narys atrodė nedalyvavęs.
3. Posėdžiai, kuriuose sprendimai priimti bendru sutarimu, individualių balsų neužfiksuoja — tokios dienos visiems nariams atrodė kaip praleistos.

Registracija viena pati problemos neišsprendžia: tai vardinis šaukimas konkrečiu momentu, todėl vėliau atvykęs ir visą dieną balsavęs narys atrodytų nedalyvavęs. Todėl buvimą patvirtina bet kuris iš dviejų požymių.

Ko šis rodiklis nerodo. Šaltiniai nenurodo neatvykimo **priežasties**. Liga, vaiko priežiūros atostogos, komandiruotė ar sąmoningas neatvykimas duomenyse atrodo vienodai. Todėl pateisinamų neatvykimų neatimame ir nesidedame, kad galime juos atskirti — apie šį apribojimą pažymime prie kiekvieno skaičiaus. Žemas rodiklis savaime nėra kaltinimas.

Kada rodiklis nerodomas. Jei į nario mandato laikotarpį patenka mažiau nei 3 posėdžių dienos, procentas neskaičiuojamas ir nerodomas: procentas iš vienos dienos nėra procentas. Tai liečia narius, kurie mandato atsisakė iš karto po išrinkimo.

Šaltiniai: apps.lrs.lt registracijų rezultatai (p2b.ad_sp_registracijos_rezultatai) ir balsavimų rezultatai (p2b.ad_sp_balsavimo_rezultatai); mandato datos iš Seimo narių sąrašo (data_nuo / data_iki).$mv$,
     '2026-08-12T09:00:00+00:00', '2026-08-26T09:00:00+00:00')
ON CONFLICT (metric_key, version) DO NOTHING;
