import { mount } from 'svelte';
import App from './App.svelte';
import './styles/themes.css';
import './styles/tokens.css';
import './styles/app.css';
import sprite from './styles/icons.svg?raw';

const icons = document.createElement('div');
icons.hidden = true;
icons.innerHTML = sprite;
document.body.prepend(icons);
mount(App, { target: document.getElementById('app')! });
