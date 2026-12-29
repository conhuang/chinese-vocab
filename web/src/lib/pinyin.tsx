import React from 'react';
import type { PinyinSyllable } from '../types';

interface PinyinDisplayProps {
  syllables: PinyinSyllable[];
  eink?: boolean;
  className?: string;
}

export const PinyinDisplay: React.FC<PinyinDisplayProps> = ({
  syllables,
  eink = false,
  className = '',
}) => {
  return (
    <span className={`pinyin-line ${className}`}>
      {syllables.map((s, idx) => (
        <span
          key={`${s.text}-${idx}`}
          className={`pinyin-syl tone-${s.tone}`}
        >
          {s.text}
          {eink && s.tone >= 1 && s.tone <= 4 ? (
            <sup className="eink-tone-num">{s.tone}</sup>
          ) : null}
          {idx < syllables.length - 1 ? ' ' : ''}
        </span>
      ))}
    </span>
  );
};
