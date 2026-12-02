-- Makale × ilişki tablosu satır sayıları (iki veritabanı yan yana). Salt okunur: yalnız SELECT.
-- Çalıştırmadan önce {{BIZIM_DB}} ve {{DIGER_DB}} yer tutucularını veritabanı adlarıyla değiştirin (README.md).

SELECT t.makale_id,
       t.tablo,
       SUM(t.taraf = 'bizim') AS bizde,
       SUM(t.taraf = 'diger') AS digerde
FROM (
    SELECT 'bizim' AS taraf, 'makale_hastalik'  AS tablo, makale_id FROM `{{BIZIM_DB}}`.`makale_hastalik`
    UNION ALL SELECT 'bizim', 'hastalik_semptom', makale_id FROM `{{BIZIM_DB}}`.`hastalik_semptom`
    UNION ALL SELECT 'bizim', 'hastalik_tani',    makale_id FROM `{{BIZIM_DB}}`.`hastalik_tani`
    UNION ALL SELECT 'bizim', 'hastalik_tedavi',  makale_id FROM `{{BIZIM_DB}}`.`hastalik_tedavi`
    UNION ALL SELECT 'bizim', 'sonuc',            makale_id FROM `{{BIZIM_DB}}`.`sonuc`
    UNION ALL SELECT 'diger', 'makale_hastalik',  makale_id FROM `{{DIGER_DB}}`.`makale_hastalik`
    UNION ALL SELECT 'diger', 'hastalik_semptom', makale_id FROM `{{DIGER_DB}}`.`hastalik_semptom`
    UNION ALL SELECT 'diger', 'hastalik_tani',    makale_id FROM `{{DIGER_DB}}`.`hastalik_tani`
    UNION ALL SELECT 'diger', 'hastalik_tedavi',  makale_id FROM `{{DIGER_DB}}`.`hastalik_tedavi`
    UNION ALL SELECT 'diger', 'sonuc',            makale_id FROM `{{DIGER_DB}}`.`sonuc`
) AS t
GROUP BY t.makale_id, t.tablo
ORDER BY t.makale_id, FIELD(t.tablo, 'makale_hastalik', 'hastalik_semptom', 'hastalik_tani', 'hastalik_tedavi', 'sonuc');
