import "./styles/main.css";
import "./styles/aiFloat.css";
import "./styles/kronosEval.css";
import "./styles/deliveryReview.css";
import "./styles/stockInsight.css";
import "./styles/pickHorizons.css";
import { initDashboardCore } from "./legacy/dashboardCore.js";
import { initAiFloatAssistant } from "./modules/aiFloatAssistant";
import { initKronosEvalPanel } from "./modules/kronosEvalPanel";
import { initDeliveryReviewPanel } from "./modules/deliveryReviewPanel";
import { initStockInsightPanel } from "./modules/stockInsightPanel";
import { initPickHorizonsPanel } from "./modules/pickHorizonsPanel";

const bridge = initDashboardCore();
initAiFloatAssistant(bridge);
initKronosEvalPanel(bridge);
initDeliveryReviewPanel(bridge);
initStockInsightPanel(bridge);
initPickHorizonsPanel(bridge);
