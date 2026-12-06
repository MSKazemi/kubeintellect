/** The API key lives in this tab's session storage: gone when the tab closes. */

const SLOT = "ki.apiKey";

export const readKey = (): string | null => sessionStorage.getItem(SLOT);
export const saveKey = (key: string): void => sessionStorage.setItem(SLOT, key);
export const clearKey = (): void => sessionStorage.removeItem(SLOT);
