"""A nonpersistent WKWebView, in a native sibling of the trusted workspace."""
import ctypes

import AppKit
from Foundation import NSObject, NSURL, NSURLRequest
import objc
import WebKit


class PreviewWebView(WebKit.WKWebView):
    # WebKit can hit-test even unmatched drag types. Refuse the full AppKit
    # destination sequence without passing the pasteboard to WebKit.
    def draggingEntered_(self, sender):
        return AppKit.NSDragOperationNone

    def draggingUpdated_(self, sender):
        return AppKit.NSDragOperationNone

    def draggingExited_(self, sender):
        pass

    def prepareForDragOperation_(self, sender):
        return False

    def performDragOperation_(self, sender):
        return False


# Explicit protocol validation in PyObjC 13.1 can cache an opaque block
# before the selector is bound. Let WebKit's NSObject metadata supply the
# callable signatures for these optional delegate methods instead.
class PreviewDelegate(NSObject):
    def observeValueForKeyPath_ofObject_change_context_(self, key, view, change, context):
        preview = self.preview
        if preview.closing or preview.view is None:
            return
        if key == 'URL':
            preview.navigated(None)
            if not preview.loading:
                preview.system.Enable(self.allowed(preview.view.GetCurrentURL()))
        elif key == 'canGoBack':
            preview.back.Enable(view.canGoBack())
        elif key == 'canGoForward':
            preview.forward.Enable(view.canGoForward())
        elif key == 'loading':
            # A fragment request can go idle without starting a document load.
            # Leave real loads to the finish/failure delegates, even when idle.
            if view.isLoading():
                if not preview.loading:
                    self.awaiting_start = True
                    preview.start()
            elif self.awaiting_start:
                self.awaiting_start = False
                if preview.loading:
                    preview.loaded(None)
        else:
            objc.super(PreviewDelegate, self).observeValueForKeyPath_ofObject_change_context_(key, view, change, context)

    def webView_decidePolicyForNavigationAction_decisionHandler_(self, view, action, decide):
        policy = WebKit.WKNavigationActionPolicyCancel
        try:
            if (not self.preview.closing and action.targetFrame() is not None
                    and not (hasattr(action, 'shouldPerformDownload') and action.shouldPerformDownload())
                    and self.allowed(str(action.request().URL().absoluteString()))):
                policy = WebKit.WKNavigationActionPolicyAllow
        finally:
            decide(policy)

    def webView_decidePolicyForNavigationResponse_decisionHandler_(self, view, response, decide):
        policy = WebKit.WKNavigationResponsePolicyCancel
        try:
            if (not self.preview.closing and response.canShowMIMEType()
                    and self.allowed(str(response.response().URL().absoluteString()))):
                policy = WebKit.WKNavigationResponsePolicyAllow
            elif not self.preview.closing:
                self.preview.finish('Downloads are disabled in previews.')
        finally:
            decide(policy)

    def webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_(self, view, options, frame, reply):
        reply(None)

    def webView_didStartProvisionalNavigation_(self, view, navigation):
        if not self.preview.closing:
            self.awaiting_start = False
            self.preview.start()

    def webView_didCommitNavigation_(self, view, navigation):
        if not self.preview.closing:
            self.preview.navigated(None)

    def webView_didFinishNavigation_(self, view, navigation):
        if not self.preview.closing:
            self.preview.loaded(None)

    def webView_didFailProvisionalNavigation_withError_(self, view, navigation, error):
        if not self.preview.closing and self.preview.loading and error.code() != -999:
            self.preview.finish('Could not load this page. Check the address and connection.')

    def webView_didFailNavigation_withError_(self, view, navigation, error):
        self.webView_didFailProvisionalNavigation_withError_(view, navigation, error)


def _check_handler_signatures():
    # An uncallable decision handler aborts the app on first navigation.
    # Check before giving WebKit a delegate, including the file-panel denial.
    for method, argument in (
        (PreviewDelegate.webView_decidePolicyForNavigationAction_decisionHandler_, b'q'),
        (PreviewDelegate.webView_decidePolicyForNavigationResponse_decisionHandler_, b'q'),
        (PreviewDelegate.webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_, b'@'),
    ):
        block = method.__metadata__()['arguments'][-1]
        signature = block.get('callable') or {}
        types = tuple(arg.get('type') for arg in signature.get('arguments', ()))
        if (block.get('type') != b'@?' or signature.get('retval', {}).get('type') != b'v'
                or types != (b'^v', argument)):
            raise RuntimeError('Unsupported WebKit completion handler signature')


class MacPage:
    def __init__(self, surface, preview, allowed):
        _check_handler_signatures()
        parent = objc.objc_object(c_void_p=ctypes.c_void_p(surface.GetHandle()))
        config = WebKit.WKWebViewConfiguration.alloc().init()
        config.setWebsiteDataStore_(WebKit.WKWebsiteDataStore.nonPersistentDataStore())
        config.preferences().setJavaScriptCanOpenWindowsAutomatically_(False)
        if config.websiteDataStore().isPersistent():
            raise RuntimeError('Private web storage unavailable')
        self.view = PreviewWebView.alloc().initWithFrame_configuration_(parent.bounds(), config)
        if not isinstance(self.view, PreviewWebView):
            raise RuntimeError('Protected preview unavailable')
        self.view.unregisterDraggedTypes()
        types = self.view.registeredDraggedTypes()
        if types is None or len(types) != 0:
            raise RuntimeError('Cannot disable preview drops')
        self.delegate = PreviewDelegate.alloc().init()
        self.delegate.preview = preview
        self.delegate.allowed = allowed
        self.delegate.awaiting_start = False
        self._observed = []
        try:
            self.view.setNavigationDelegate_(self.delegate)
            self.view.setUIDelegate_(self.delegate)
            self.view.setAllowsLinkPreview_(False)
            self.view.setAutoresizingMask_(AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable)
            for key in ('URL', 'canGoBack', 'canGoForward', 'loading'):
                self.view.addObserver_forKeyPath_options_context_(self.delegate, key, 0, None)
                self._observed.append(key)
            parent.addSubview_(self.view)
        except Exception:
            self.close()
            raise

    def LoadURL(self, url):
        request = NSURLRequest.requestWithURL_(NSURL.URLWithString_(url))
        self.delegate.awaiting_start = True
        return self.view.loadRequest_(request) is not None

    def GetCurrentURL(self):
        url = self.view.URL()
        return str(url.absoluteString()) if url else ''

    def GoBack(self):
        self.view.goBack()

    def GoForward(self):
        self.view.goForward()

    def CanGoBack(self):
        return self.view.canGoBack()

    def CanGoForward(self):
        return self.view.canGoForward()

    def Reload(self):
        self.view.reload()

    def Stop(self):
        self.view.stopLoading()

    def close(self):
        if self.view is None:
            return
        for key in self._observed:
            self.view.removeObserver_forKeyPath_(self.delegate, key)
        self.view.setNavigationDelegate_(None)
        self.view.setUIDelegate_(None)
        self.Stop()
        self.view.removeFromSuperview()
        self.view = self.delegate = None
