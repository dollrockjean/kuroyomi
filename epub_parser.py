import zipfile
import io
import os
import re
import uuid
import base64
import html
import mimetypes
import xml.etree.ElementTree as ET

def safe_fromstring(data):
    """ET.fromstring that refuses entity declarations (billion-laughs bombs); a plain DOCTYPE is still fine."""
    text = data.decode('utf-8', 'ignore') if isinstance(data, (bytes, bytearray)) else data
    # expat in Python 3.9 has no expansion limit, and UTF-16 documents hide the marker from a byte search
    if re.search(r'<!ENTITY', text, re.I) or (isinstance(data, (bytes, bytearray)) and re.search(rb'<\x00?!\x00?E\x00?N\x00?T\x00?I\x00?T\x00?Y', bytes(data), re.I)):
        raise ValueError("Invalid EPUB format: XML entity declarations are not allowed")
    return ET.fromstring(data)

def clean_tag(tag):
    if '}' in tag:
        return tag.split('}', 1)[1]
    return tag

from html_sanitizer import sanitize_html  # noqa: E402  (allowlist sanitizer; replaces the old regex blacklist)

COMMON_ABBREVIATIONS = {
    "e.g", "i.e", "etc", "vs", "a.m", "p.m", "p.s", "mr", "mrs", "ms", "dr", "prof", "jr", "sr", "st"
}
COMMON_EXTENSIONS = {
    "com", "org", "net", "io", "gov", "edu", "html", "htm", "jpg", "png", "epub", "pdf", "txt", "ai", "co", "me", "cc", "uk"
}

def deobfuscate_censored_words(text):
    """
    Restores words that were obfuscated by web novel profanity filters with internal dots.
    For example: 'cl.u.s.t.ered' -> 'clustered', 'f.u.c.k' -> 'fuck', 's.h.i.t' -> 'shit', 'b.i.t.c.h' -> 'bitch'.
    Preserves acronyms (e.g. 'U.S.A.'), valid abbreviations ('e.g.', '10 a.m.'), and web domains ('example.com').
    """
    if not text:
        return text

    def replace_dotted(match):
        tok = match.group(0)
        parts = tok.split(".")
        if len(parts) < 2:
            return tok

        # Acronyms with all uppercase single-letter parts: U.S.A, U.K, F.B.I
        if all(len(p) == 1 and p.isupper() for p in parts):
            return tok

        # Known common abbreviations
        if tok.lower() in COMMON_ABBREVIATIONS:
            return tok

        # Domain names or file extensions
        if parts[-1].lower() in COMMON_EXTENSIONS:
            return tok

        # Missing space between sentences e.g. "run.He" -> "run. He"
        if len(parts) == 2 and len(parts[0]) > 1 and len(parts[1]) > 1 and parts[1][0].isupper():
            return f"{parts[0]}. {parts[1]}"

        # If it has single-letter parts or short parts separated by dots inside a word
        if any(len(p) == 1 for p in parts) or len(tok.replace(".", "")) > 2:
            return tok.replace(".", "")

        return tok

    parts = re.split(r'(<[^>]+>)', text)
    cleaned_parts = []
    for part in parts:
        if part.startswith('<') and part.endswith('>'):
            cleaned_parts.append(part)
        else:
            cleaned = re.sub(r'\b[A-Za-z]+(?:\.[A-Za-z]+)+\b', replace_dotted, part)
            cleaned_parts.append(cleaned)
    return "".join(cleaned_parts)

def clean_paragraph_text(text):
    """Normalize weird spaces, unicode non-breaking spaces, and collapse consecutive whitespace."""
    if not text:
        return ""
    # Normalize non-breaking spaces and unicode spaces to regular space
    text = re.sub(r'(&nbsp;|&#160;|&#xa0;|\u00a0|[\u2000-\u200b\u3000])', ' ', text)
    # Strip inline style attributes from spans or inner tags (removes hardcoded justify, word-spacing, etc.)
    text = re.sub(r'\s+style=(["\'])[^"\']*\1', '', text, flags=re.I)
    # Strip empty inline spans
    text = re.sub(r'<(?:span|font)[^>]*>\s*</(?:span|font)>', '', text, flags=re.I)
    # De-obfuscate censorship filter dots (e.g. cl.u.s.t.ered -> clustered)
    text = deobfuscate_censored_words(text)
    # Collapse multiple consecutive whitespace characters without damaging HTML tags
    parts = re.split(r'(<[^>]+>)', text)
    cleaned_parts = []
    for part in parts:
        if part.startswith('<') and part.endswith('>'):
            cleaned_parts.append(part)
        else:
            collapsed = re.sub(r'[ \t\r\n]+', ' ', part)
            cleaned_parts.append(collapsed)
    return "".join(cleaned_parts).strip()

def extract_chapter_number(title):
    """Extract numeric chapter identifier if present (e.g. 'Chapter 42' -> 42.0)."""
    if not title:
        return None
    m = re.search(r'\b(?:chapter|ch|ep|episode|act)\b\.?\s*([0-9]+(?:\.[0-9]+)?)', title, re.I)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            pass
    m = re.search(r'^\s*([0-9]+(?:\.[0-9]+)?)\s*[:\.\-\s]', title)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            pass
    return None

def normalize_title(title):
    """Normalize title for duplicate matching: lowercase, strip punctuation & prefixes."""
    if not title:
        return ""
    t = re.sub(r'^(?:vol(?:ume)?\.?\s*[0-9]+[:\s\-]*)', '', title.strip(), flags=re.I)
    return re.sub(r'[^a-z0-9]', '', t.lower())

def compute_chapter_fingerprint(content_html):
    """Generate normalized text fingerprint (first 140 alphanumeric chars) for duplicate detection."""
    if not content_html:
        return ""
    plain = re.sub(r'<[^>]+>', '', content_html).strip().lower()
    return re.sub(r'[^a-z0-9]', '', plain)[:140]

def get_opf_path(zf):
    try:
        container = zf.read('META-INF/container.xml')
        root = safe_fromstring(container)
        for elem in root.iter():
            if clean_tag(elem.tag) == 'rootfile':
                return elem.attrib.get('full-path')
    except Exception:
        pass
    for name in zf.namelist():
        if name.endswith('.opf'):
            return name
    return None

def extract_cover_data(zf, opf_root, manifest, base_dir):
    cover_href = None
    for meta in opf_root.iter():
        if clean_tag(meta.tag) == 'meta' and meta.attrib.get('name') == 'cover':
            cover_id = meta.attrib.get('content')
            if cover_id in manifest:
                cover_href = manifest[cover_id].get('href')
                break
                
    if not cover_href:
        for item in manifest.values():
            props = item.get('properties', '')
            if 'cover-image' in props:
                cover_href = item.get('href')
                break

    if not cover_href:
        for item_id, item in manifest.items():
            media = item.get('media-type', '')
            href = item.get('href', '')
            if media.startswith('image/') and ('cover' in item_id.lower() or 'cover' in href.lower()):
                cover_href = href
                break

    if cover_href:
        try:
            full_path = (base_dir + cover_href).lstrip('/')
            norm_path = os.path.normpath(full_path).replace('\\', '/')
            if norm_path not in zf.namelist():
                for name in zf.namelist():
                    if name.endswith(os.path.basename(cover_href)):
                        norm_path = name
                        break
            if norm_path in zf.namelist():
                data = zf.read(norm_path)
                mime = mimetypes.guess_type(norm_path)[0] or 'image/jpeg'
                b64 = base64.b64encode(data).decode('utf-8')
                return f"data:{mime};base64,{b64}"
        except Exception:
            pass
    return None

def parse_nav_toc(zf, base_dir, manifest):
    ncx_href = None
    for item in manifest.values():
        if item.get('media-type') == 'application/x-dtbncx+xml':
            ncx_href = item.get('href')
            break
            
    toc_map = {}
    if ncx_href:
        try:
            ncx_path = (base_dir + ncx_href).lstrip('/')
            norm_path = os.path.normpath(ncx_path).replace('\\', '/')
            if norm_path in zf.namelist():
                tree = safe_fromstring(zf.read(norm_path))
                for navpoint in tree.iter():
                    if clean_tag(navpoint.tag) == 'navPoint':
                        label_text = ''
                        content_src = ''
                        for child in navpoint:
                            ctag = clean_tag(child.tag)
                            if ctag == 'navLabel':
                                for sub in child:
                                    if clean_tag(sub.tag) == 'text' and sub.text:
                                        label_text = sub.text.strip()
                            elif ctag == 'content':
                                content_src = child.attrib.get('src', '').split('#')[0]
                        if content_src and label_text:
                            key = os.path.basename(content_src)
                            if key not in toc_map:
                                toc_map[key] = label_text
        except Exception:
            pass
    return toc_map

def _loose_text_to_breaks(fragment):
    """Text sitting between p/h blocks (list items, table cells, bare divs) becomes its own paragraphs, in order."""
    fragment = re.sub(r'</?(?:p|h[1-6]|blockquote|div|section|article|ul|ol|li|dl|dt|dd|table|thead|tbody|tfoot|tr|pre|figure|figcaption)(?=[\s>/])[^>]*>', '<br/><br/>', fragment, flags=re.I)
    return re.sub(r'</?(?:td|th)(?=[\s>/])[^>]*>', ' ', fragment, flags=re.I)

def clean_html_content(raw_html, zf, base_dir):
    body_match = re.search(r'<body[^>]*>(.*?)</body>', raw_html, re.I | re.S)
    content = body_match.group(1) if body_match else raw_html
    
    content = re.sub(r'<script[^>]*>.*?</script>', '', content, flags=re.I | re.S)
    content = re.sub(r'<style[^>]*>.*?</style>', '', content, flags=re.I | re.S)
    # Strip hardcoded white/light colors that cause white-on-white text issues
    content = re.sub(r'color\s*:\s*(?:white|#fff(?:fff)?|rgba?\([^)]+\))\s*;?', '', content, flags=re.I)
    content = re.sub(r'background(?:-color)?\s*:\s*(?:white|#fff(?:fff)?|rgba?\([^)]+\))\s*;?', '', content, flags=re.I)
    content = re.sub(r'\s+(?:bgcolor|text|color)=["\'][^"\']*["\']', '', content, flags=re.I)

    def replace_img(match):
        attrs = match.group(1)
        src_m = re.search(r'src=["\']([^"\']+)["\']', attrs, re.I)
        if not src_m:
            return match.group(0)
        img_src = src_m.group(1)
        if img_src.startswith('data:') or img_src.startswith('http'):
            return match.group(0)
        try:
            full_img_path = os.path.normpath(os.path.join(base_dir, img_src)).replace('\\', '/').lstrip('/')
            if full_img_path not in zf.namelist():
                for name in zf.namelist():
                    if name.endswith(os.path.basename(img_src)):
                        full_img_path = name
                        break
            if full_img_path in zf.namelist():
                img_data = zf.read(full_img_path)
                # Skip individual inline images exceeding 3MB to prevent RAM exhaustion
                if len(img_data) > 3 * 1024 * 1024:
                    return ''
                mime = mimetypes.guess_type(full_img_path)[0] or 'image/jpeg'
                b64 = base64.b64encode(img_data).decode('utf-8')
                new_src = f'src="data:{mime};base64,{b64}"'
                new_attrs = re.sub(r'src=["\'][^"\']+["\']', new_src, attrs, flags=re.I)
                return f'<img {new_attrs} class="reader-image" loading="lazy" />'
        except Exception:
            pass
        return match.group(0)

    content = re.sub(r'<img\s+([^>]*?)>', replace_img, content, flags=re.I)
    content = re.sub(r'<hr[^>]*>', '<br/><br/>', content, flags=re.I)

    # Strategy: Find all leaf text blocks and split into distinct paragraphs
    # (?=[\s>/]) so <pre>, <param>, <progress> are not mistaken for <p>
    content = re.sub(r'<head[^>]*>.*?</head>', '', content, flags=re.I | re.S)
    raw_blocks = []
    last_end = 0
    for m in re.finditer(r'<(p|h[1-6]|blockquote)(?=[\s>/])[^>]*>(.*?)</\1>', content, re.I | re.S):
        raw_blocks.append(('p', _loose_text_to_breaks(content[last_end:m.start()])))
        raw_blocks.append((m.group(1), m.group(2)))
        last_end = m.end()
    raw_blocks.append(('p', _loose_text_to_breaks(content[last_end:])))
    if len(raw_blocks) == 2:  # no p/h/blockquote at all: use the div/br fallback below
        raw_blocks = []

    clean_blocks = []
    pid = 0

    if raw_blocks:
        for tag, inner in raw_blocks:
            # If inner contains nested paragraph/heading tags, extract leaf children
            if re.search(r'<(p|h[1-6])(?=[\s>/])[^>]*>', inner, re.I):
                nested = re.findall(r'<(p|h[1-6])(?=[\s>/])[^>]*>(.*?)</\1>', inner, re.I | re.S)
                for n_tag, n_inner in nested:
                    sub_parts = re.split(r'(?:<br\s*/?>\s*){2,}|\n\s*\n', n_inner, flags=re.I)
                    for sub in sub_parts:
                        cleaned_sub = clean_paragraph_text(sub)
                        plain = re.sub(r'<[^>]+>', '', cleaned_sub).strip()
                        plain = html.unescape(plain)
                        if plain or ('<img' in cleaned_sub.lower()):
                            is_heading = n_tag.lower().startswith('h')
                            p_class = "reader-heading" if is_heading else "reader-paragraph"
                            clean_blocks.append(f'<{n_tag} class="{p_class}" data-pid="{pid}" id="p-{pid}">{cleaned_sub}</{n_tag}>')
                            pid += 1
                continue

            # Check if this block contains multiple visual paragraphs separated by <br><br>
            sub_parts = re.split(r'(?:<br\s*/?>\s*){2,}|\n\s*\n', inner, flags=re.I)
            for sub in sub_parts:
                cleaned_sub = clean_paragraph_text(sub)
                plain = re.sub(r'<[^>]+>', '', cleaned_sub).strip()
                plain = html.unescape(plain)
                if plain or ('<img' in cleaned_sub.lower()):
                    is_heading = tag.lower().startswith('h')
                    p_class = "reader-heading" if is_heading else "reader-paragraph"
                    clean_blocks.append(f'<{tag} class="{p_class}" data-pid="{pid}" id="p-{pid}">{cleaned_sub}</{tag}>')
                    pid += 1
    else:
        # Fallback for EPUBs with only <div> or pure <br> text
        sub_parts = re.split(r'</?(?:div|section|article)[^>]*>|(?:<br\s*/?>\s*){1,}|\n\s*\n', content, flags=re.I)
        for sub in sub_parts:
            cleaned_sub = clean_paragraph_text(sub)
            plain = re.sub(r'<[^>]+>', '', cleaned_sub).strip()
            plain = html.unescape(plain)
            if plain or ('<img' in cleaned_sub.lower()):
                clean_blocks.append(f'<p class="reader-paragraph" data-pid="{pid}" id="p-{pid}">{cleaned_sub}</p>')
                pid += 1

    formatted_html = sanitize_html("\n".join(clean_blocks))
    word_count = len(re.sub(r'<[^>]+>', '', formatted_html).split())
    return formatted_html, word_count

def parse_single_epub(file_bytes, file_name=""):
    zf = zipfile.ZipFile(io.BytesIO(file_bytes))

    # Decompression bomb safeguard
    MAX_UNCOMPRESSED_SIZE = 150 * 1024 * 1024  # 150 MB
    MAX_FILES_COUNT = 3000
    total_uncompressed = 0
    file_count = 0
    for zinfo in zf.infolist():
        file_count += 1
        total_uncompressed += zinfo.file_size
        if file_count > MAX_FILES_COUNT or total_uncompressed > MAX_UNCOMPRESSED_SIZE:
            raise ValueError(f"EPUB exceeds safe extraction limits (potential decompression bomb in {file_name})")

    opf_path = get_opf_path(zf)
    if not opf_path:
        raise ValueError(f"Invalid EPUB format: missing package OPF in {file_name}")
        
    base_dir = os.path.dirname(opf_path)
    if base_dir and not base_dir.endswith('/'):
        base_dir += '/'
        
    opf_xml = zf.read(opf_path)
    opf_root = safe_fromstring(opf_xml)
    
    metadata = {
        'title': '',
        'author': 'Unknown Author',
        'description': '',
        'cover_data': None
    }
    for elem in opf_root.iter():
        tag = clean_tag(elem.tag)
        if tag == 'title' and not metadata['title']:
            metadata['title'] = elem.text.strip() if elem.text else ''
        elif tag == 'creator' and metadata['author'] == 'Unknown Author':
            metadata['author'] = elem.text.strip() if elem.text else 'Unknown Author'
        elif tag == 'description' and not metadata['description']:
            metadata['description'] = elem.text.strip() if elem.text else ''
            
    if not metadata['title']:
        metadata['title'] = os.path.splitext(file_name)[0] or 'Untitled Novel'
        
    manifest = {}
    for item in opf_root.iter():
        if clean_tag(item.tag) == 'item':
            manifest[item.attrib.get('id')] = {
                'href': item.attrib.get('href'),
                'media-type': item.attrib.get('media-type'),
                'properties': item.attrib.get('properties', '')
            }
            
    metadata['cover_data'] = extract_cover_data(zf, opf_root, manifest, base_dir)
    toc_map = parse_nav_toc(zf, base_dir, manifest)
    
    spine_hrefs = []
    for itemref in opf_root.iter():
        if clean_tag(itemref.tag) == 'itemref':
            idref = itemref.attrib.get('idref')
            if idref in manifest:
                spine_hrefs.append(manifest[idref]['href'])
                
    chapters = []
    ch_idx = 1
    for href in spine_hrefs:
        full_href = (base_dir + href).lstrip('/')
        norm_href = os.path.normpath(full_href).replace('\\', '/')
        if norm_href not in zf.namelist():
            for name in zf.namelist():
                if name.endswith(os.path.basename(href)):
                    norm_href = name
                    break
        if norm_href not in zf.namelist():
            continue
            
        raw_html = zf.read(norm_href).decode('utf-8', errors='ignore')
        
        base_name = os.path.basename(href)
        ch_title = toc_map.get(base_name)
        if not ch_title:
            h1_m = re.search(r'<h[1-2][^>]*>(.*?)</h[1-2]>', raw_html, re.I | re.S)
            if h1_m:
                ch_title = re.sub(r'<[^>]+>', '', h1_m.group(1)).strip()
            else:
                title_m = re.search(r'<title[^>]*>(.*?)</title>', raw_html, re.I | re.S)
                if title_m:
                    ch_title = re.sub(r'<[^>]+>', '', title_m.group(1)).strip()
        if not ch_title or len(ch_title) > 120:
            ch_title = f"Chapter {ch_idx}"

        # Extract explicit chapter number if present in title (e.g. "Chapter 201: Pain")
        ch_num_match = re.search(r'(?:chapter|ch|c)[\s._-]*(\d+)', ch_title, re.I)
        assigned_index = int(ch_num_match.group(1)) if ch_num_match else ch_idx

        formatted_html, word_count = clean_html_content(raw_html, zf, base_dir)
        if word_count > 0 or '<img' in formatted_html:
            chapters.append({
                'chapter_index': assigned_index,
                'title': ch_title,
                'content_html': formatted_html,
                'word_count': word_count
            })
            ch_idx += 1

    # Converted EPUBs often store one page per file: fold page files into real chapters.
    from chaptering import repair_chapters
    chapters = repair_chapters(chapters)

    return {
        'metadata': metadata,
        'chapters': chapters
    }

def detect_volume_number(filename, title):
    patterns = [
        r'(?:vol(?:ume)?|part|book|v)[\s._-]*(\d+)',
        r'[-_ ](\d+)(?:\.epub)?$'
    ]
    for p in patterns:
        m = re.search(p, filename, re.I)
        if m:
            return int(m.group(1))
        m2 = re.search(p, title, re.I)
        if m2:
            return int(m2.group(1))
    return 1

def extract_base_novel_title(title, filename):
    t = title
    t = re.sub(r'[-–—: ]*(?:vol(?:ume)?|part|book|v)[\s._-]*\d+.*$', '', t, flags=re.I).strip()
    if not t or len(t) < 3:
        f = os.path.splitext(filename)[0]
        t = re.sub(r'[-–—: ]*(?:vol(?:ume)?|part|book|v)[\s._-]*\d+.*$', '', f, flags=re.I).strip()
    return t or title
