-- Aynı makalede, aynı ilişki tablosunda kanıt cümlesi birebir aynı olan satırlar (baştaki / sondaki boşluk hariç).
-- Salt okunur: yalnız SELECT. {{BIZIM_DB}} / {{DIGER_DB}} yer tutucularını değiştirin (README.md).
-- Not: Bu sorgu yalnız birebir aynı cümleleri gösterir. Python karşılaştırması (python -m src.normal_karsilastir iliski)
-- ayrıca normalize eşitlik / içerme ve varlık eşleşmesine bakar; sayılar bu nedenle farklı olabilir.

SELECT 'makale_hastalik' AS tablo, b.makale_id, b.satir_no AS bizim_satir_no, d.satir_no AS diger_satir_no,
       b.kanit_sayfa AS bizim_kanit_sayfa, d.kanit_sayfa AS diger_kanit_sayfa, b.kanit_cumle
FROM `{{BIZIM_DB}}`.`makale_hastalik` AS b
JOIN `{{DIGER_DB}}`.`makale_hastalik` AS d ON d.makale_id = b.makale_id AND TRIM(d.kanit_cumle) = TRIM(b.kanit_cumle)
UNION ALL
SELECT 'hastalik_semptom', b.makale_id, b.satir_no, d.satir_no, b.kanit_sayfa, d.kanit_sayfa, b.kanit_cumle
FROM `{{BIZIM_DB}}`.`hastalik_semptom` AS b
JOIN `{{DIGER_DB}}`.`hastalik_semptom` AS d ON d.makale_id = b.makale_id AND TRIM(d.kanit_cumle) = TRIM(b.kanit_cumle)
UNION ALL
SELECT 'hastalik_tani', b.makale_id, b.satir_no, d.satir_no, b.kanit_sayfa, d.kanit_sayfa, b.kanit_cumle
FROM `{{BIZIM_DB}}`.`hastalik_tani` AS b
JOIN `{{DIGER_DB}}`.`hastalik_tani` AS d ON d.makale_id = b.makale_id AND TRIM(d.kanit_cumle) = TRIM(b.kanit_cumle)
UNION ALL
SELECT 'hastalik_tedavi', b.makale_id, b.satir_no, d.satir_no, b.kanit_sayfa, d.kanit_sayfa, b.kanit_cumle
FROM `{{BIZIM_DB}}`.`hastalik_tedavi` AS b
JOIN `{{DIGER_DB}}`.`hastalik_tedavi` AS d ON d.makale_id = b.makale_id AND TRIM(d.kanit_cumle) = TRIM(b.kanit_cumle)
UNION ALL
SELECT 'sonuc', b.makale_id, b.satir_no, d.satir_no, b.kanit_sayfa, d.kanit_sayfa, b.kanit_cumle
FROM `{{BIZIM_DB}}`.`sonuc` AS b
JOIN `{{DIGER_DB}}`.`sonuc` AS d ON d.makale_id = b.makale_id AND TRIM(d.kanit_cumle) = TRIM(b.kanit_cumle)
ORDER BY makale_id, tablo, bizim_satir_no, diger_satir_no;
