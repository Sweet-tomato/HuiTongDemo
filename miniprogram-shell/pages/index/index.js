var DEFAULT_HOST = "192.168.0.14:8767";
var PATH = "/static/miniprogram.html";

Page({
  data: {
    url: "",
    host: DEFAULT_HOST
  },
  onLoad: function () {
    var saved = wx.getStorageSync("demoHost");
    if (saved) this.setData({ host: saved });
  },
  onHost: function (e) {
    this.setData({ host: e.detail.value });
  },
  open: function () {
    var host = (this.data.host || "").trim();
    if (!host) return;
    var url = /^https?:\/\//i.test(host) ? host : "http://" + host + PATH;
    wx.setStorageSync("demoHost", host);
    this.setData({ url: url });
  }
});
