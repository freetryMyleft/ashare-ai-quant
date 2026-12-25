import "./styles/main.css";
import "./styles/aiFloat.css";
import { initDashboardCore } from "./legacy/dashboardCore.js";
import { initAiFloatAssistant } from "./modules/aiFloatAssistant";

const bridge = initDashboardCore();
initAiFloatAssistant(bridge);
