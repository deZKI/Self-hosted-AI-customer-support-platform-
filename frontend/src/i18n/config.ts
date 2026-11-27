'use client';

import i18n from 'i18next';
import { initReactI18next } from 'react-i18next';
import LanguageDetector from 'i18next-browser-languagedetector';

import ruRUCommon from '../locales/ru-RU/common.json';
import ruRUAuth from '../locales/ru-RU/auth.json';
import enUSCommon from '../locales/en-US/common.json';
import enUSAuth from '../locales/en-US/auth.json';
import { resolveAppLocale } from './resolveLocale';

export { resolveAppLocale } from './resolveLocale';

// JSON.parse(JSON.stringify(...)) — чтобы бандлер не выкинул JSON при tree-shake.
const ruRUCommonData = JSON.parse(JSON.stringify(ruRUCommon));
const ruRUAuthData = JSON.parse(JSON.stringify(ruRUAuth));
const enUSCommonData = JSON.parse(JSON.stringify(enUSCommon));
const enUSAuthData = JSON.parse(JSON.stringify(enUSAuth));

// Ключ localStorage `basjoo_locale` не меняем — совместимость со старыми установками.
const getInitialLanguage = (): string => {
  if (typeof window !== 'undefined') {
    return resolveAppLocale(localStorage.getItem('basjoo_locale'));
  }
  return 'ru-RU';
};

const resources = {
  'ru-RU': {
    common: ruRUCommonData,
    auth: ruRUAuthData,
  },
  'en-US': {
    common: enUSCommonData,
    auth: enUSAuthData,
  },
} as const;

i18n
  .use(LanguageDetector)
  .use(initReactI18next)
  .init({
    resources,
    lng: getInitialLanguage(),
    fallbackLng: 'ru-RU',
    supportedLngs: ['ru-RU', 'en-US'],
    nonExplicitSupportedLngs: false,
    load: 'currentOnly',
    defaultNS: 'common',
    ns: ['common', 'auth'],
    detection: {
      order: ['localStorage'],
      lookupLocalStorage: 'basjoo_locale',
      caches: ['localStorage'],
      convertDetectedLanguage: (lng: string) => resolveAppLocale(lng),
    },
    react: {
      useSuspense: false,
    },
    interpolation: {
      escapeValue: false,
    },
    saveMissing: false,
  });

export default i18n;
