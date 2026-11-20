-- ============================================================================
-- MEVZUAT ETKİ ANALİZİ VE DÜZENLEME ASİSTANI - SURREALDB VERİTABANI ŞEMASI
-- ============================================================================

USE NS mevzuat_ns DB mevzuat_db;

-- ----------------------------------------------------------------------------
-- 1. MEVZUAT DÜĞÜM TABLOSU (Üst Kapsayıcı Belge Düğümü)
-- Norm Seviyeleri:
--   1: Kanun (Örn: 2547 Sayılı Yükseköğretim Kanunu)
--   2: YÖK Çerçeve Yönetmeliği
--   3: Üniversite Yönetmeliği (Örn: Lisans Eğitim-Öğretim Yönetmeliği)
--   4: Yönerge / Senato Esasları
-- ----------------------------------------------------------------------------
DEFINE TABLE OVERWRITE mevzuat SCHEMALESS;

DEFINE FIELD OVERWRITE ad ON TABLE mevzuat TYPE string;
DEFINE FIELD OVERWRITE norm_turu ON TABLE mevzuat TYPE string;
DEFINE FIELD OVERWRITE norm_seviyesi ON TABLE mevzuat TYPE int
    ASSERT $value >= 1 AND $value <= 4;
DEFINE FIELD OVERWRITE yururluk_tarihi ON TABLE mevzuat TYPE option<string>;

-- ----------------------------------------------------------------------------
-- 2. MADDE DÜĞÜM TABLOSU (Temel Arama, Hiyerarşi ve Vektör Birimi)
-- ----------------------------------------------------------------------------
DEFINE TABLE OVERWRITE madde SCHEMALESS;

DEFINE FIELD OVERWRITE mevzuat_id ON TABLE madde TYPE any;
DEFINE FIELD OVERWRITE bolum ON TABLE madde TYPE option<string>;
DEFINE FIELD OVERWRITE madde_no ON TABLE madde TYPE string;
DEFINE FIELD OVERWRITE madde_basligi ON TABLE madde TYPE option<string>;
DEFINE FIELD OVERWRITE tam_metin ON TABLE madde TYPE string;
DEFINE FIELD OVERWRITE fikralar ON TABLE madde TYPE option<array>;
DEFINE FIELD OVERWRITE embedding ON TABLE madde TYPE option<array<float>>;

-- ----------------------------------------------------------------------------
-- 3. HNSW VEKTÖR İNDEKSİ (4096 Boyutlu - qwen3-embedding-8b)
-- ----------------------------------------------------------------------------
REMOVE INDEX IF EXISTS idx_madde_embedding ON TABLE madde;
DEFINE INDEX OVERWRITE idx_madde_embedding ON TABLE madde FIELDS embedding HNSW DIMENSION 4096 DIST COSINE;

-- ----------------------------------------------------------------------------
-- 4. GRAF KENAR TABLOSU (Maddeler Arası Yönlü Hukuki Atıf İlişkileri)
-- İlişki Tipleri:
--   - DAYANAK_ALIR
--   - SURE_VEYA_SAYI_BAGLAR
--   - ISTISNA_GETIRIR
--   - USUL_BELIRLER
--   - KAVRAM_TANIMLAR
-- ----------------------------------------------------------------------------
DEFINE TABLE OVERWRITE atif_yapar TYPE RELATION IN madde OUT madde SCHEMALESS;

DEFINE FIELD OVERWRITE iliski_tipi ON TABLE atif_yapar TYPE string
    ASSERT $value IN [
        'DAYANAK_ALIR',
        'SURE_VEYA_SAYI_BAGLAR',
        'ISTISNA_GETIRIR',
        'USUL_BELIRLER',
        'KAVRAM_TANIMLAR'
    ];
DEFINE FIELD OVERWRITE atif_metni ON TABLE atif_yapar TYPE option<string>;
DEFINE FIELD OVERWRITE fikra_no ON TABLE atif_yapar TYPE option<string>;
