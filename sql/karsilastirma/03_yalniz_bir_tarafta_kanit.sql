-- Kanıt cümlesi yalnız bir veritabanında geçen ilişki satırları (aynı makale + aynı tablo içinde, birebir cümle).
-- Salt okunur: yalnız SELECT. {{BIZIM_DB}} / {{DIGER_DB}} yer tutucularını değiştirin (README.md).
-- "yalniz_bizde" / "yalniz_digerde" yalnız konumu belirtir; hiçbir taraf referans değildir.

SELECT * FROM (
    SELECT 'yalniz_bizde' AS durum, 'makale_hastalik' AS tablo, b.makale_id, b.satir_no, b.kanit_sayfa, b.kanit_cumle
    FROM `{{BIZIM_DB}}`.`makale_hastalik` AS b
    WHERE NOT EXISTS (SELECT 1 FROM `{{DIGER_DB}}`.`makale_hastalik` AS d
                      WHERE d.makale_id = b.makale_id AND TRIM(d.kanit_cumle) = TRIM(b.kanit_cumle))
    UNION ALL
    SELECT 'yalniz_bizde', 'hastalik_semptom', b.makale_id, b.satir_no, b.kanit_sayfa, b.kanit_cumle
    FROM `{{BIZIM_DB}}`.`hastalik_semptom` AS b
    WHERE NOT EXISTS (SELECT 1 FROM `{{DIGER_DB}}`.`hastalik_semptom` AS d
                      WHERE d.makale_id = b.makale_id AND TRIM(d.kanit_cumle) = TRIM(b.kanit_cumle))
    UNION ALL
    SELECT 'yalniz_bizde', 'hastalik_tani', b.makale_id, b.satir_no, b.kanit_sayfa, b.kanit_cumle
    FROM `{{BIZIM_DB}}`.`hastalik_tani` AS b
    WHERE NOT EXISTS (SELECT 1 FROM `{{DIGER_DB}}`.`hastalik_tani` AS d
                      WHERE d.makale_id = b.makale_id AND TRIM(d.kanit_cumle) = TRIM(b.kanit_cumle))
    UNION ALL
    SELECT 'yalniz_bizde', 'hastalik_tedavi', b.makale_id, b.satir_no, b.kanit_sayfa, b.kanit_cumle
    FROM `{{BIZIM_DB}}`.`hastalik_tedavi` AS b
    WHERE NOT EXISTS (SELECT 1 FROM `{{DIGER_DB}}`.`hastalik_tedavi` AS d
                      WHERE d.makale_id = b.makale_id AND TRIM(d.kanit_cumle) = TRIM(b.kanit_cumle))
    UNION ALL
    SELECT 'yalniz_bizde', 'sonuc', b.makale_id, b.satir_no, b.kanit_sayfa, b.kanit_cumle
    FROM `{{BIZIM_DB}}`.`sonuc` AS b
    WHERE NOT EXISTS (SELECT 1 FROM `{{DIGER_DB}}`.`sonuc` AS d
                      WHERE d.makale_id = b.makale_id AND TRIM(d.kanit_cumle) = TRIM(b.kanit_cumle))
    UNION ALL
    SELECT 'yalniz_digerde', 'makale_hastalik', d.makale_id, d.satir_no, d.kanit_sayfa, d.kanit_cumle
    FROM `{{DIGER_DB}}`.`makale_hastalik` AS d
    WHERE NOT EXISTS (SELECT 1 FROM `{{BIZIM_DB}}`.`makale_hastalik` AS b
                      WHERE b.makale_id = d.makale_id AND TRIM(b.kanit_cumle) = TRIM(d.kanit_cumle))
    UNION ALL
    SELECT 'yalniz_digerde', 'hastalik_semptom', d.makale_id, d.satir_no, d.kanit_sayfa, d.kanit_cumle
    FROM `{{DIGER_DB}}`.`hastalik_semptom` AS d
    WHERE NOT EXISTS (SELECT 1 FROM `{{BIZIM_DB}}`.`hastalik_semptom` AS b
                      WHERE b.makale_id = d.makale_id AND TRIM(b.kanit_cumle) = TRIM(d.kanit_cumle))
    UNION ALL
    SELECT 'yalniz_digerde', 'hastalik_tani', d.makale_id, d.satir_no, d.kanit_sayfa, d.kanit_cumle
    FROM `{{DIGER_DB}}`.`hastalik_tani` AS d
    WHERE NOT EXISTS (SELECT 1 FROM `{{BIZIM_DB}}`.`hastalik_tani` AS b
                      WHERE b.makale_id = d.makale_id AND TRIM(b.kanit_cumle) = TRIM(d.kanit_cumle))
    UNION ALL
    SELECT 'yalniz_digerde', 'hastalik_tedavi', d.makale_id, d.satir_no, d.kanit_sayfa, d.kanit_cumle
    FROM `{{DIGER_DB}}`.`hastalik_tedavi` AS d
    WHERE NOT EXISTS (SELECT 1 FROM `{{BIZIM_DB}}`.`hastalik_tedavi` AS b
                      WHERE b.makale_id = d.makale_id AND TRIM(b.kanit_cumle) = TRIM(d.kanit_cumle))
    UNION ALL
    SELECT 'yalniz_digerde', 'sonuc', d.makale_id, d.satir_no, d.kanit_sayfa, d.kanit_cumle
    FROM `{{DIGER_DB}}`.`sonuc` AS d
    WHERE NOT EXISTS (SELECT 1 FROM `{{BIZIM_DB}}`.`sonuc` AS b
                      WHERE b.makale_id = d.makale_id AND TRIM(b.kanit_cumle) = TRIM(d.kanit_cumle))
) AS x
ORDER BY x.makale_id, x.tablo, x.durum, x.satir_no;
