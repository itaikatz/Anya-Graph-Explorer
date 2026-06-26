// Typed API client, generated from the backend's OpenAPI schema.
// Regenerate types after backend changes with: npm run gen:api
import createClient from "openapi-fetch";
import type { paths, components } from "./schema";

// Default to the same host the page is served from, port 8000 — so accessing
// the frontend from a phone (http://<pc-ip>:5173) hits the backend at
// <pc-ip>:8000, not the phone's own localhost. Override with VITE_API_URL.
const rawApiUrl = import.meta.env.VITE_API_URL ?? `http://${location.hostname}:8000`;
// If VITE_API_URL is set without a scheme (easy to do — e.g. Railway shows the
// bare domain), assume https so the URL stays valid.
export const baseUrl = /^https?:\/\//.test(rawApiUrl) ? rawApiUrl : `https://${rawApiUrl}`;

export const api = createClient<paths>({ baseUrl });

// Convenience aliases for the schema types used across the UI.
export type Edge = components["schemas"]["Edge"];
export type QueryResponse = components["schemas"]["QueryResponse"];
export type NodeSearchResponse = components["schemas"]["NodeSearchResponse"];
export type NeighborhoodResponse = components["schemas"]["NeighborhoodResponse"];
export type PathResponse = components["schemas"]["PathResponse"];
