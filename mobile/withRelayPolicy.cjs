const { withMainApplication } = require('expo/config-plugins');

// RN iOS uses SocketRocket, which does not follow redirects. On Android the
// native WebSocket client inherits OkHttp's defaults, not browser policy.
function install(source) {
  const anchor = 'super.onCreate()';
  const policy = `com.facebook.react.modules.websocket.WebSocketModule.setCustomClientBuilder { builder ->
      builder.followRedirects(false).followSslRedirects(false)
    }`;
  if (source.includes(policy)) return source;
  if (source.split(anchor).length !== 2) throw new Error('Cannot install Suite WebSocket policy');
  return source.replace(anchor, `${anchor}\n    ${policy}`);
}

module.exports = config => withMainApplication(config, config => {
  if (config.modResults.language !== 'kt') throw new Error('Expected a Kotlin Expo app');
  config.modResults.contents = install(config.modResults.contents);
  return config;
});
module.exports.install = install;
