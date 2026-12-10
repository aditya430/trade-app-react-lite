import React from 'react';
import {setupPresentation} from './terminalPresentation.js';
import './setupBadges.css';
export default function SetupBadge({value,source}){const {label,tone}=setupPresentation(value,source);return label?<span className={`pnlChip setupBadge setupBadge--${tone}`}>{label}</span>:null;}
