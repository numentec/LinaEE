create or replace PROCEDURE                 LINAEE_SHOPPINGCARTPRODUCTS
(
    PDEPTO IN VARCHAR2 DEFAULT '%',
    PCAT IN VARCHAR2 DEFAULT '0',
    PSCAT IN VARCHAR2 DEFAULT '0',
    PBRANDS IN VARCHAR2,
    PCIA IN VARCHAR2 DEFAULT '01',
    P_INSTOCK_OPERATOR IN VARCHAR2 DEFAULT NULL,
    P_INSTOCK_VALUE IN NUMBER DEFAULT NULL,
    P_INSTOCK_VALUE_TO IN NUMBER DEFAULT NULL,
    P_INTRANSIT_OPERATOR IN VARCHAR2 DEFAULT NULL,
    P_INTRANSIT_VALUE IN NUMBER DEFAULT NULL,
    P_INTRANSIT_VALUE_TO IN NUMBER DEFAULT NULL,
    P_INFUTURE_OPERATOR IN VARCHAR2 DEFAULT NULL,
    P_INFUTURE_VALUE IN NUMBER DEFAULT NULL,
    P_INFUTURE_VALUE_TO IN NUMBER DEFAULT NULL,
    P_COLOR IN VARCHAR2 DEFAULT NULL,
    P_ACABADO IN VARCHAR2 DEFAULT NULL,
    P_DESCRIPS IN VARCHAR2 DEFAULT NULL,
    P_DESCRIP_TEXT IN VARCHAR2 DEFAULT NULL,
    P_SKU_PREFIX IN VARCHAR2 DEFAULT NULL,
    P_SIZE IN VARCHAR2 DEFAULT NULL,
    P_SIZES IN VARCHAR2 DEFAULT NULL,
    P_COLORS IN VARCHAR2 DEFAULT NULL,
    P_ACABADOS IN VARCHAR2 DEFAULT NULL,
    RESULTSET OUT SYS_REFCURSOR
) AS
    query_str VARCHAR2(16000);
    vPDEPTO VARCHAR2(100);
    is_PBRANDS NUMBER;

    v_instock_min_active NUMBER := 0;
    v_instock_min NUMBER;
    v_instock_max_active NUMBER := 0;
    v_instock_max NUMBER;
    v_instock_exclude_active NUMBER := 0;
    v_instock_exclude NUMBER;
    v_intransit_min_active NUMBER := 0;
    v_intransit_min NUMBER;
    v_intransit_max_active NUMBER := 0;
    v_intransit_max NUMBER;
    v_intransit_exclude_active NUMBER := 0;
    v_intransit_exclude NUMBER;
    v_infuture_min_active NUMBER := 0;
    v_infuture_min NUMBER;
    v_infuture_max_active NUMBER := 0;
    v_infuture_max NUMBER;
    v_infuture_exclude_active NUMBER := 0;
    v_infuture_exclude NUMBER;
    v_color_active NUMBER := 0;
    v_color_pattern VARCHAR2(200);
    v_acabado_active NUMBER := 0;
    v_acabado_pattern VARCHAR2(200);
    c_max_descrips CONSTANT NUMBER := 30;
    -- Bound into SQL, so it must stay within the 4000-byte SQL VARCHAR2 limit.
    v_descrips VARCHAR2(4000) := P_DESCRIPS;
    v_descrips_active NUMBER := 0;
    v_descrip_text_active NUMBER := 0;
    v_descrip_text_pattern VARCHAR2(200);
    v_sku_prefix_active NUMBER := 0;
    v_sku_prefix_pattern VARCHAR2(200);
    v_size_active NUMBER := 0;
    v_size_pattern VARCHAR2(200);
    -- Lists are bound into SQL, so they must stay within the 4000-byte SQL VARCHAR2 limit.
    v_sizes VARCHAR2(4000) := P_SIZES;
    v_sizes_active NUMBER := 0;
    v_colors VARCHAR2(4000) := P_COLORS;
    v_colors_active NUMBER := 0;
    v_acabados VARCHAR2(4000) := P_ACABADOS;
    v_acabados_active NUMBER := 0;

    PROCEDURE normalize_filter(
        p_operator IN VARCHAR2,
        p_value IN NUMBER,
        p_value_to IN NUMBER,
        p_min_active OUT NUMBER,
        p_min OUT NUMBER,
        p_max_active OUT NUMBER,
        p_max OUT NUMBER,
        p_exclude_active OUT NUMBER,
        p_exclude OUT NUMBER
    ) IS
    BEGIN
        p_min_active := 0;
        p_min := NULL;
        p_max_active := 0;
        p_max := NULL;
        p_exclude_active := 0;
        p_exclude := NULL;

        IF p_operator IS NULL THEN
            IF p_value IS NOT NULL OR p_value_to IS NOT NULL THEN
                RAISE_APPLICATION_ERROR(-20001, 'Filter operator is required');
            END IF;
            RETURN;
        END IF;

        IF p_operator NOT IN ('eq', 'ne', 'gt', 'gte', 'lt', 'lte', 'between') THEN
            RAISE_APPLICATION_ERROR(-20002, 'Unsupported stock filter operator');
        END IF;

        IF p_value IS NULL OR p_value <> TRUNC(p_value) THEN
            RAISE_APPLICATION_ERROR(-20003, 'Stock filter values must be integers');
        END IF;

        IF p_operator = 'between' THEN
            IF p_value_to IS NULL OR p_value_to <> TRUNC(p_value_to)
               OR p_value > p_value_to THEN
                RAISE_APPLICATION_ERROR(-20004, 'Invalid stock filter range');
            END IF;
        ELSIF p_value_to IS NOT NULL THEN
            RAISE_APPLICATION_ERROR(-20005, 'Second value is only valid for between');
        END IF;

        IF p_operator = 'eq' THEN
            p_min_active := 1;
            p_min := p_value;
            p_max_active := 1;
            p_max := p_value;
        ELSIF p_operator = 'ne' THEN
            p_exclude_active := 1;
            p_exclude := p_value;
        ELSIF p_operator = 'gt' THEN
            p_min_active := 1;
            p_min := p_value + 1;
        ELSIF p_operator = 'gte' THEN
            p_min_active := 1;
            p_min := p_value;
        ELSIF p_operator = 'lt' THEN
            p_max_active := 1;
            p_max := p_value - 1;
        ELSIF p_operator = 'lte' THEN
            p_max_active := 1;
            p_max := p_value;
        ELSE
            p_min_active := 1;
            p_min := p_value;
            p_max_active := 1;
            p_max := p_value_to;
        END IF;
    END normalize_filter;

    -- Escapes LIKE wildcards so user text is matched literally.
    FUNCTION like_pattern(p_text IN VARCHAR2) RETURN VARCHAR2 IS
        v_text VARCHAR2(100) := TRIM(p_text);
    BEGIN
        IF v_text IS NULL THEN
            RETURN NULL;
        END IF;

        IF LENGTH(v_text) > 50 THEN
            RAISE_APPLICATION_ERROR(-20006, 'Text filter is too long');
        END IF;

        RETURN '%'
            || UPPER(REPLACE(REPLACE(REPLACE(v_text, '\', '\\'), '%', '\%'), '_', '\_'))
            || '%';
    END like_pattern;

    FUNCTION prefix_pattern(p_text IN VARCHAR2) RETURN VARCHAR2 IS
        v_text VARCHAR2(100) := TRIM(p_text);
    BEGIN
        IF v_text IS NULL THEN
            RETURN NULL;
        END IF;

        IF LENGTH(v_text) > 50 THEN
            RAISE_APPLICATION_ERROR(-20008, 'SKU prefix is too long');
        END IF;

        RETURN UPPER(REPLACE(REPLACE(REPLACE(v_text, '\', '\\'), '%', '\%'), '_', '\_'))
            || '%';
    END prefix_pattern;

    -- Lists arrive CHR(30)-delimited; returns 1 when the list is present.
    FUNCTION check_list(p_list IN VARCHAR2) RETURN NUMBER IS
    BEGIN
        IF p_list IS NULL THEN
            RETURN 0;
        END IF;

        IF REGEXP_COUNT(p_list, '[^' || CHR(30) || ']+') > c_max_descrips THEN
            RAISE_APPLICATION_ERROR(-20007, 'Too many items selected in a filter');
        END IF;

        RETURN 1;
    END check_list;
BEGIN
    vPDEPTO := CASE WHEN PDEPTO = '0' THEN '%' ELSE PDEPTO END;
    is_PBRANDS := LENGTH(TRIM(PBRANDS));

    normalize_filter(
        P_INSTOCK_OPERATOR, P_INSTOCK_VALUE, P_INSTOCK_VALUE_TO,
        v_instock_min_active, v_instock_min,
        v_instock_max_active, v_instock_max,
        v_instock_exclude_active, v_instock_exclude
    );
    normalize_filter(
        P_INTRANSIT_OPERATOR, P_INTRANSIT_VALUE, P_INTRANSIT_VALUE_TO,
        v_intransit_min_active, v_intransit_min,
        v_intransit_max_active, v_intransit_max,
        v_intransit_exclude_active, v_intransit_exclude
    );
    normalize_filter(
        P_INFUTURE_OPERATOR, P_INFUTURE_VALUE, P_INFUTURE_VALUE_TO,
        v_infuture_min_active, v_infuture_min,
        v_infuture_max_active, v_infuture_max,
        v_infuture_exclude_active, v_infuture_exclude
    );

    v_color_pattern := like_pattern(P_COLOR);
    IF v_color_pattern IS NOT NULL THEN
        v_color_active := 1;
    END IF;

    v_acabado_pattern := like_pattern(P_ACABADO);
    IF v_acabado_pattern IS NOT NULL THEN
        v_acabado_active := 1;
    END IF;

    -- Lists are bound as values, never concatenated.
    v_descrips_active := check_list(v_descrips);
    v_sizes_active := check_list(v_sizes);
    v_colors_active := check_list(v_colors);
    v_acabados_active := check_list(v_acabados);

    v_size_pattern := like_pattern(P_SIZE);
    IF v_size_pattern IS NOT NULL THEN
        v_size_active := 1;
    END IF;

    v_descrip_text_pattern := like_pattern(P_DESCRIP_TEXT);
    IF v_descrip_text_pattern IS NOT NULL THEN
        v_descrip_text_active := 1;
    END IF;

    v_sku_prefix_pattern := prefix_pattern(P_SKU_PREFIX);
    IF v_sku_prefix_pattern IS NOT NULL THEN
        v_sku_prefix_active := 1;
    END IF;

    query_str :=
           'SELECT * FROM ( '
        || 'SELECT sku AS "id", '
        || '       NVL(sku, ''no_image'') || ''.jpg'' AS "image", '
        || '       descrip AS "name", '
        || '       precio AS "price", '
        || '       descrip_en AS "description", '
        || '       barcode AS "barcode", '
        || '       empaque_numero AS "package", '
        || '       cubicaje AS "volume", '
        || '       peso AS "weight", '
        || '       stock AS "stock", '
        || '       CASE '
        || '           WHEN instock < 0 THEN GREATEST(intransit_original + instock, 0) '
        || '           ELSE intransit_original '
        || '       END AS "intransit", '
        || '       CASE '
        || '           WHEN instock < 0 '
        || '           THEN infuture_original + GREATEST(intransit_original + instock, 0) '
        || '           ELSE infuture_original '
        || '       END AS "infuture", '
        || '       store_reserved AS "store_reserved", '
        || '       store_reserved_future AS "store_reserved_future", '
        || '       instock AS "instock", '
        || '       co_marca AS "brand", '
        || '       colores AS "color", '
        || '       cla1 AS "acabado", '
        || '       talla_descripcion AS "size" '
        || 'FROM ( '
        || '    SELECT sku, descrip, precio, descrip_en, co_marca, colores, cla1, talla_descripcion, '
        || '           barcode, empaque_numero, cubicaje, peso, '
        || '           NVL(cant_fisica, 0) AS stock, '
        || '           NVL(cant_transito, 0) AS intransit_original, '
        || '           NVL(cant_transito_fut, 0) AS infuture_original, '
        || '           NVL(cant_comprometida, 0) AS store_reserved, '
        || '           NVL(cant_comprometida_fut, 0) AS store_reserved_future, '
        || '           NVL(cant_fisica, 0) '
        || '             - NVL(cant_comprometida, 0) '
        || '             - NVL(cant_comprometida_fut, 0) AS instock '
        || '    FROM DMC.LINAEE_CATALOGOXLOC_VW '
        || '    WHERE NVL(cant_fisica + cant_transito + cant_transito_fut, 0) > 0 '
        || '      AND (bodega = ''BC1'' OR bodega IS NULL)'
        || '      AND co_subcat LIKE :PDEPTO '
        || '      AND (:PCAT = ''0'' OR co_cat = TO_NUMBER(:PCAT)) '
        || '      AND (:PSCAT = ''0'' OR co_dep = TO_NUMBER(:PSCAT)) ';

    IF is_PBRANDS > 0 THEN
        query_str := query_str || ' AND co_marca IN (' || PBRANDS || ') ';
    END IF;

    query_str := query_str
        || ') ) '
        || 'WHERE (:COLOR_ACTIVE = 0 OR UPPER("color") LIKE :COLOR_PATTERN ESCAPE ''\'') '
        || '  AND (:ACABADO_ACTIVE = 0 OR UPPER("acabado") LIKE :ACABADO_PATTERN ESCAPE ''\'') '
        || '  AND (:DESC_ACTIVE = 0 OR "name" IN ( '
        || '       SELECT REGEXP_SUBSTR(:DESC_LIST, ''[^' || CHR(30) || ']+'', 1, LEVEL) '
        || '       FROM dual '
        || '       CONNECT BY LEVEL <= REGEXP_COUNT(:DESC_COUNT, ''[^' || CHR(30) || ']+''))) '
        || '  AND (:DTEXT_ACTIVE = 0 OR UPPER("name") LIKE :DTEXT_PATTERN ESCAPE ''\'') '
        || '  AND (:SIZE_ACTIVE = 0 OR UPPER("size") LIKE :SIZE_PATTERN ESCAPE ''\'') '
        || '  AND (:SIZES_ACTIVE = 0 OR "size" IN ( '
        || '       SELECT REGEXP_SUBSTR(:SIZES_LIST, ''[^' || CHR(30) || ']+'', 1, LEVEL) '
        || '       FROM dual '
        || '       CONNECT BY LEVEL <= REGEXP_COUNT(:SIZES_COUNT, ''[^' || CHR(30) || ']+''))) '
        || '  AND (:COLORS_ACTIVE = 0 OR "color" IN ( '
        || '       SELECT REGEXP_SUBSTR(:COLORS_LIST, ''[^' || CHR(30) || ']+'', 1, LEVEL) '
        || '       FROM dual '
        || '       CONNECT BY LEVEL <= REGEXP_COUNT(:COLORS_COUNT, ''[^' || CHR(30) || ']+''))) '
        || '  AND (:ACABADOS_ACTIVE = 0 OR "acabado" IN ( '
        || '       SELECT REGEXP_SUBSTR(:ACABADOS_LIST, ''[^' || CHR(30) || ']+'', 1, LEVEL) '
        || '       FROM dual '
        || '       CONNECT BY LEVEL <= REGEXP_COUNT(:ACABADOS_COUNT, ''[^' || CHR(30) || ']+''))) '
        || '  AND (:SKU_PREFIX_ACTIVE = 0 OR UPPER(TO_CHAR("id")) LIKE :SKU_PREFIX_PATTERN ESCAPE ''\'') '
        || '  AND (:NOW_MIN_ACTIVE = 0 OR "instock" >= :NOW_MIN) '
        || '  AND (:NOW_MAX_ACTIVE = 0 OR "instock" <= :NOW_MAX) '
        || '  AND (:NOW_EXCLUDE_ACTIVE = 0 OR "instock" <> :NOW_EXCLUDE) '
        || '  AND (:TRAN_MIN_ACTIVE = 0 OR "intransit" >= :TRAN_MIN) '
        || '  AND (:TRAN_MAX_ACTIVE = 0 OR "intransit" <= :TRAN_MAX) '
        || '  AND (:TRAN_EXCLUDE_ACTIVE = 0 OR "intransit" <> :TRAN_EXCLUDE) '
        || '  AND (:FUT_MIN_ACTIVE = 0 OR "infuture" >= :FUT_MIN) '
        || '  AND (:FUT_MAX_ACTIVE = 0 OR "infuture" <= :FUT_MAX) '
        || '  AND (:FUT_EXCLUDE_ACTIVE = 0 OR "infuture" <> :FUT_EXCLUDE) '
        || 'ORDER BY "id" DESC';

    OPEN RESULTSET FOR query_str
        USING vPDEPTO, PCAT, PCAT, PSCAT, PSCAT,
              v_color_active, v_color_pattern,
              v_acabado_active, v_acabado_pattern,
              v_descrips_active, v_descrips, v_descrips,
              v_descrip_text_active, v_descrip_text_pattern,
              v_size_active, v_size_pattern,
              v_sizes_active, v_sizes, v_sizes,
              v_colors_active, v_colors, v_colors,
              v_acabados_active, v_acabados, v_acabados,
              v_sku_prefix_active, v_sku_prefix_pattern,
              v_instock_min_active, v_instock_min,
              v_instock_max_active, v_instock_max,
              v_instock_exclude_active, v_instock_exclude,
              v_intransit_min_active, v_intransit_min,
              v_intransit_max_active, v_intransit_max,
              v_intransit_exclude_active, v_intransit_exclude,
              v_infuture_min_active, v_infuture_min,
              v_infuture_max_active, v_infuture_max,
              v_infuture_exclude_active, v_infuture_exclude;
END LINAEE_SHOPPINGCARTPRODUCTS;