import type { SourceType } from '../types';

const CJK_RE = /[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]/g;

/**
 * Validates that a URL is strictly http:// or https://.
 * Returns normalized href or null if empty/invalid/unsafe (e.g. javascript:, data:).
 */
export function sanitizeHttpUrl(url?: string | null): string | null {
  if (!url) return null;
  const trimmed = url.trim();
  if (!trimmed) return null;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
      return parsed.href;
    }
    return null;
  } catch {
    return null;
  }
}

export function countCjkChars(text: string): number {
  const matches = text.match(CJK_RE);
  return matches ? matches.length : 0;
}

export function getSourceBadgeLabel(sourceType?: SourceType | string | null): string {
  switch (sourceType) {
    case 'kobo':
      return 'Kobo';
    case 'text':
      return 'Web';
    case 'manual':
      return 'Manual';
    case 'video':
      return 'YouTube';
    default:
      return 'Kobo';
  }
}

export function getSourceGroupLabel(sourceType: SourceType): string {
  switch (sourceType) {
    case 'kobo':
      return 'Kobo';
    case 'text':
      return 'Web / Text';
    case 'manual':
      return 'Manual';
    case 'video':
      return 'YouTube';
    default:
      return sourceType;
  }
}

export function getSourceBadgeClass(sourceType?: SourceType | string | null): string {
  switch (sourceType) {
    case 'text':
      return 'source-type-badge source-type-text';
    case 'manual':
      return 'source-type-badge source-type-manual';
    case 'video':
      return 'source-type-badge source-type-video';
    case 'kobo':
    default:
      return 'source-type-badge source-type-kobo';
  }
}

/**
 * Builds the CSP-safe Desktop Browser Bookmarklet (SPEC §7.2B):
 * - Walks up from selection.anchorNode to nearest block-level ancestor
 *   (p, div, li, blockquote, article, td, dd, h1-h6)
 * - Trims enclosing sentence around 。！？!? to <= 180 chars
 * - Opens a 460x580 popup to <origin>/capture?word=...&context=...&title=...&url=...
 */
export function buildBookmarkletCode(origin: string): string {
  const safeOrigin = origin.replace(/\/+$/, '');
  const fn = [
    '(function(){',
    'var s=window.getSelection?window.getSelection():null;',
    'var w=(s?s.toString():"").replace(/\\s+/g," ").trim();',
    'var ctx="";',
    'if(s&&s.rangeCount&&w){',
    'var n=s.anchorNode;',
    'var el=n&&n.nodeType===1?n:(n?n.parentElement:null);',
    'var blk=/^(P|DIV|LI|BLOCKQUOTE|ARTICLE|TD|DD|H[1-6])$/;',
    'while(el&&!blk.test(el.tagName)&&el.parentElement&&el!==document.body){el=el.parentElement;}',
    'var raw=((el&&el.innerText)||((n&&n.textContent)||"")).replace(/\\s+/g," ").trim();',
    'var idx=raw.indexOf(w);',
    'if(idx>=0){',
    'var st=0,en=raw.length,p=/[。！？!?\\n]/;',
    'for(var i=idx-1;i>=0;i--){if(p.test(raw[i])){st=i+1;break;}}',
    'for(var j=idx+w.length;j<raw.length;j++){if(p.test(raw[j])){en=j+1;break;}}',
    'ctx=raw.slice(st,en).trim();',
    'if(ctx.length>180){',
    'var pos=ctx.indexOf(w);',
    'var half=Math.floor((180-w.length)/2);',
    'var a=Math.max(0,pos-half);',
    'var b=Math.min(ctx.length,a+180);',
    'ctx=(a>0?"…":"")+ctx.slice(a,b).trim()+(b<ctx.length?"…":"");',
    '}',
    '}else if(raw.length<=180){ctx=raw;}',
    '}',
    `var base=${JSON.stringify(safeOrigin + '/capture')};`,
    'var u=base+"?word="+encodeURIComponent(w)+"&context="+encodeURIComponent(ctx)+"&title="+encodeURIComponent(document.title||"")+"&url="+encodeURIComponent(location.href||"");',
    'window.open(u,"moci_capture","width=460,height=580,resizable=yes,scrollbars=yes");',
    '})();',
  ].join('');
  return `javascript:${fn}`;
}
