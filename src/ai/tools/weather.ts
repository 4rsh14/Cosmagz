import { AITool, ToolExecutionContext, ToolResult } from "./registry";

const WMO_CODES: Record<number, string> = {
  0: "صاف و آفتابی ☀️",
  1: "عمدتاً صاف 🌤",
  2: "نیمه‌ابری ⛅",
  3: "تمام‌ابری ☁️",
  45: "مه‌آلود 🌫",
  48: "مه یخ‌زده 🌫",
  51: "نم‌نم باران خفیف 🌦",
  53: "نم‌نم باران معتدل 🌦",
  55: "نم‌نم باران شدید 🌧",
  56: "باران ریزه یخ‌بندان خفیف 🌧❄️",
  57: "باران ریزه یخ‌بندان شدید 🌧❄️",
  61: "باران ملایم 🌧",
  63: "باران متوسط 🌧",
  65: "باران شدید 🌧",
  66: "باران منجمد خفیف 🌧❄️",
  67: "باران منجمد شدید 🌧❄️",
  71: "بارش برف خفیف 🌨",
  73: "بارش برف متوسط 🌨",
  75: "بارش برف سنگین ❄️",
  77: "دانه‌های برف ❄️",
  80: "رگبار باران پراکنده 🌦",
  81: "رگبار باران معتدل 🌧",
  82: "رگبار باران سیل‌آسا ⛈",
  85: "رگبار برف سبک 🌨",
  86: "رگبار برف سنگین ❄️",
  95: "رعد و برق ⚡",
  96: "رعد و برق همراه با تگرگ خفیف ⛈",
  99: "رعد و برق همراه با تگرگ شدید ⛈",
};

export class WeatherTool implements AITool {
  readonly name = "weather";
  readonly description =
    "Get current weather for a city using Open-Meteo. Returns temperature, " +
    "humidity, wind speed, and weather condition in Persian. Use when user asks about weather.";

  readonly parameters = {
    type: "object" as const,
    properties: {
      city: {
        type: "string",
        description: "City name (in Persian or English, e.g. 'تهران', 'Tehran', 'مشهد')",
      },
    },
    required: ["city"],
  };

  private readonly fetchFn: typeof fetch;
  private readonly timeoutMs: number;

  constructor(options: { fetchFn?: typeof fetch; timeoutMs?: number } = {}) {
    this.fetchFn = options.fetchFn ?? fetch;
    this.timeoutMs = options.timeoutMs ?? 10_000;
  }

  async execute(
    args: Record<string, unknown>,
    _context?: ToolExecutionContext
  ): Promise<ToolResult> {
    const city = typeof args.city === "string" ? args.city.trim() : "";
    if (!city) {
      return { success: false, error: "City parameter is required." };
    }

    try {
      // 1. Geocoding lookup
      const geoUrl = `https://geocoding-api.open-meteo.com/v1/search?name=${encodeURIComponent(
        city
      )}&count=1&language=fa`;

      const geoRes = await this.fetchWithTimeout(geoUrl);
      if (!geoRes.ok) {
        return {
          success: false,
          error: `Geocoding failed with status ${geoRes.status}`,
        };
      }

      const geoData = (await geoRes.json()) as {
        results?: Array<{
          name: string;
          country?: string;
          latitude: number;
          longitude: number;
        }>;
      };

      if (!geoData.results || geoData.results.length === 0) {
        return { success: false, error: `شهر '${city}' یافت نشد.` };
      }

      const location = geoData.results[0];

      // 2. Weather forecast
      const forecastUrl = `https://api.open-meteo.com/v1/forecast?latitude=${location.latitude}&longitude=${location.longitude}&current=temperature_2m,relative_humidity_2m,wind_speed_10m,weather_code`;

      const forecastRes = await this.fetchWithTimeout(forecastUrl);
      if (!forecastRes.ok) {
        return {
          success: false,
          error: `Forecast failed with status ${forecastRes.status}`,
        };
      }

      const forecastData = (await forecastRes.json()) as {
        current?: {
          temperature_2m?: number;
          relative_humidity_2m?: number;
          wind_speed_10m?: number;
          weather_code?: number;
        };
      };

      const current = forecastData.current || {};
      const code = current.weather_code ?? -1;
      const desc = WMO_CODES[code] || "نامشخص";
      const cityName = location.name || city;
      const country = location.country ? ` (${location.country})` : "";

      const content =
        `وضعیت هوای ${cityName}${country}:\n` +
        `• وضعیت: ${desc}\n` +
        `• دما: \`${current.temperature_2m ?? "N/A"}°C\`\n` +
        `• رطوبت: \`${current.relative_humidity_2m ?? "N/A"}%\`\n` +
        `• سرعت باد: \`${current.wind_speed_10m ?? "N/A"} km/h\``;

      return {
        success: true,
        data: {
          city: cityName,
          country: location.country,
          temperature: current.temperature_2m,
          humidity: current.relative_humidity_2m,
          windSpeed: current.wind_speed_10m,
          condition: desc,
          formatted: content,
        },
      };
    } catch (err) {
      return {
        success: false,
        error: `Weather request failed: ${err instanceof Error ? err.message : String(err)}`,
      };
    }
  }

  private async fetchWithTimeout(url: string): Promise<Response> {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), this.timeoutMs);
    try {
      return await this.fetchFn(url, {
        headers: { "User-Agent": "cosmagz-bot/1.0" },
        signal: controller.signal,
      });
    } finally {
      clearTimeout(timeoutId);
    }
  }
}
